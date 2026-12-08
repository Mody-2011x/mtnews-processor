import json
import os
import subprocess
import uuid
import time
from flask import Flask, request, jsonify, send_from_directory

app = Flask(__name__)
WORK = os.environ.get("TMPDIR", "/tmp") + "/mtnews"
os.makedirs(WORK, exist_ok=True)
WATERMARK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "w4xmhqm.png")
MAX_AGE_SECONDS = 1800


@app.after_request
def add_cors(response):
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return response


def cleanup_old_files():
    now = time.time()
    try:
        for name in os.listdir(WORK):
            path = os.path.join(WORK, name)
            if os.path.isfile(path) and now - os.path.getmtime(path) > MAX_AGE_SECONDS:
                os.remove(path)
    except OSError:
        pass


def probe_media(source: str) -> tuple[float, int, int]:
    result = subprocess.run(
        ["ffprobe", "-v", "error",
         "-show_entries", "format=duration:stream=width,height",
         "-select_streams", "v:0",
         "-of", "json", source],
        capture_output=True, text=True, timeout=180,
    )
    payload = json.loads(result.stdout or "{}")
    duration = float(payload["format"]["duration"])
    streams = payload.get("streams") or []
    width = int(streams[0]["width"]) if streams else 1280
    height = int(streams[0]["height"]) if streams else 720
    return duration, width, height


def container_memory() -> dict:
    stats = {}
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            for line in handle:
                key, value = line.split(":", 1)
                if key in ("MemTotal", "MemAvailable"):
                    stats[key] = int(value.strip().split()[0]) // 1024
    except OSError:
        pass
    return stats


@app.post("/process")
def process():
    data = request.get_json(force=True, silent=True) or {}
    source = str(data.get("sourceUrl", "")).strip()
    try:
        trim = min(30.0, max(0.0, float(data.get("trimSeconds", 0) or 0)))
    except (TypeError, ValueError):
        trim = 0.0
    try:
        size = min(100.0, max(70.0, float(data.get("watermarkSize", 100) or 100)))
    except (TypeError, ValueError):
        size = 100.0

    if not source.startswith(("https://", "http://")):
        return jsonify(error="رابط الفيديو غير صالح"), 400

    cleanup_old_files()
    job = uuid.uuid4().hex
    os.makedirs(WORK, exist_ok=True)
    output = os.path.join(WORK, f"{job}.mp4")

    try:
        duration, source_width, source_height = probe_media(source)
        keep = max(0.2, duration - trim)
        scale = size / 100.0
        # Free tier has 512MB RAM: cap output to 720p, cap decoder+encoder to one thread,
        # ultrafast preset, and precompute the watermark size instead of scale2ref so the
        # filter graph never buffers extra frames.
        output_width = min(1280, source_width) // 2 * 2
        output_height = (round(source_height * output_width / source_width) // 2) * 2
        wm_width = max(2, round(output_width * scale))
        wm_height = max(2, round(output_height * scale))
        filter_chain = (
            f"[1:v]scale={wm_width}:{wm_height}[wm];"
            "[0:v][wm]overlay=(W-w)/2:(H-h)/2:format=auto"
        )
        command = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostdin",
            "-threads", "1",
            "-i", source,
            "-i", WATERMARK,
            "-filter_complex", filter_chain,
            "-map", "0:v:0", "-map", "0:a:0?",
            "-t", f"{keep:.3f}",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20",
            "-threads", "1",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k",
            "-movflags", "+faststart",
            output,
        ]
        result = subprocess.run(command, capture_output=True, text=True, timeout=1800)
        if result.returncode != 0 or not os.path.isfile(output) or os.path.getsize(output) < 1024:
            killed_by_signal = result.returncode is not None and result.returncode < 0
            if killed_by_signal:
                error = "تم إنهاء التحويل بسبب نفاد الذاكرة على الخطة المجانية (512 ميجابايت)"
            else:
                error = "فشل تحويل الفيديو على السيرفر"
            return jsonify(
                error=error,
                detail=(result.stderr or "")[-800:] or None,
                returncode=result.returncode,
            ), 500
        return jsonify(outputUrl=f"{request.host_url}files/{job}.mp4")
    except subprocess.TimeoutExpired:
        return jsonify(error="انتهت مدة المعالجة المسموحة"), 504
    except ValueError:
        return jsonify(error="تعذر قراءة مدة الفيديو، قد لا يكون المصدر متاحاً"), 422
    except Exception as exc:  # noqa: BLE001
        return jsonify(error="خطأ غير متوقع في المعالجة", detail=str(exc)[:800]), 500


@app.get("/files/<name>")
def files(name: str):
    if not name.endswith(".mp4") or "/" in name or ".." in name:
        return jsonify(error="ملف غير موجود"), 404
    return send_from_directory(WORK, name, mimetype="video/mp4", as_attachment=False)


@app.get("/health")
def health():
    memory = container_memory()
    return jsonify(ok=True, memoryMb=memory)


if __name__ == "__main__":
    os.makedirs(WORK, exist_ok=True)
    port = int(os.environ.get("PORT", "7860"))
    app.run(host="0.0.0.0", port=port)
