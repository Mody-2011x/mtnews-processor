import os
import subprocess
import uuid
import time
from flask import Flask, request, jsonify, send_from_directory

app = Flask(__name__)
WORK = "/tmp/mtnews"
WATERMARK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "w4xmhqm.png")
MAX_AGE_SECONDS = 3600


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


def probe_duration(source: str) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", source],
        capture_output=True, text=True, timeout=180,
    )
    return float(result.stdout.strip())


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
    output = os.path.join(WORK, f"{job}.mp4")

    try:
        duration = probe_duration(source)
        keep = max(0.2, duration - trim)
        scale = size / 100.0
        command = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", source,
            "-i", WATERMARK,
            "-filter_complex",
            f"[1:v][0:v]scale2ref=w=iw*{scale:.4f}:h=ih*{scale:.4f}[wm][base];"
            f"[base][wm]overlay=(W-w)/2:(H-h)/2:format=auto",
            "-map", "0:v:0", "-map", "0:a:0?",
            "-t", f"{keep:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart",
            output,
        ]
        result = subprocess.run(command, capture_output=True, text=True, timeout=1800)
        if result.returncode != 0 or not os.path.isfile(output) or os.path.getsize(output) < 1024:
            return jsonify(
                error="فشل تحويل الفيديو على السيرفر",
                detail=(result.stderr or "")[-800:] or None,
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
    return jsonify(ok=True)


if __name__ == "__main__":
    os.makedirs(WORK, exist_ok=True)
    app.run(host="0.0.0.0", port=7860)
