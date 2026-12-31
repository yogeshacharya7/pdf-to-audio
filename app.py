import hmac
import os
import re
import tempfile
import threading
import time
import uuid

from flask import Flask, Response, abort, jsonify, render_template, request, send_file

import extract
import speech

BASE = os.path.dirname(os.path.abspath(__file__))
OUTPUT = os.path.join(BASE, "output")
os.makedirs(OUTPUT, exist_ok=True)

HOSTED = bool(os.environ.get("RENDER"))  # Render sets this itself
PASSWORD = os.environ.get("APP_PASSWORD", "")
KEEP_SECONDS = 3600

MAX_MB = 100 if HOSTED else 200

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = (MAX_MB + 1) * 1024 * 1024  # a little room for the form itself
app.config["MAX_FORM_MEMORY_SIZE"] = 50 * 1024 * 1024
jobs = {}
ALLOWED = (".pdf", ".jpg", ".jpeg", ".png")
reading = threading.Lock()  # the PDF library must not be used by two threads at once


@app.before_request
def require_password():
    if HOSTED and not PASSWORD:
        return Response("Set APP_PASSWORD in Render's Environment settings.", 503)
    if PASSWORD:
        given = (request.authorization and request.authorization.password) or ""
        if not hmac.compare_digest(given.encode(), PASSWORD.encode()):
            return Response("Password required.", 401, {"WWW-Authenticate": 'Basic realm="PDF to Audio"'})


def clean_up():
    """On a server, forget finished jobs and delete their audio after an hour."""
    old = time.time() - KEEP_SECONDS
    for job_id, job in list(jobs.items()):
        if job["state"] != "working" and job["started"] < old:
            jobs.pop(job_id, None)
    for entry in list(os.scandir(OUTPUT)):
        if entry.name.endswith(".mp3") and entry.stat().st_mtime < old:
            os.remove(entry.path)


def start(work):
    """Run work(job) in the background; the page polls /status/<id>."""
    if HOSTED:
        clean_up()
    job_id = uuid.uuid4().hex
    job = jobs[job_id] = {"state": "working", "done": 0, "total": 0, "started": time.time()}

    def run():
        try:
            work(job)
            job["state"] = "done"
        except Exception as e:
            app.logger.exception("Job failed")
            job.update(state="error", error=str(e) or type(e).__name__)

    threading.Thread(target=run, daemon=True).start()
    return jsonify(id=job_id)


@app.get("/")
def index():
    return render_template("index.html", max_mb=MAX_MB)


def store(file):
    """A server has little memory, so uploads go to disk there and are deleted once read."""
    if not HOSTED:
        return file.read()
    fd, path = tempfile.mkstemp()
    os.close(fd)
    file.save(path)
    return path


@app.post("/extract")
def extract_route():
    files = request.files.getlist("files")
    if not files or not all(f.filename.lower().endswith(ALLOWED) for f in files):
        return jsonify(error="Please choose PDF, JPG or PNG files."), 400
    force_ocr = request.form.get("ocr") == "1"
    sources = [(store(f), f.filename.rsplit(".", 1)[1].lower()) for f in files]

    def work(job):
        try:
            with reading:
                text, pages, ocr = extract.extract(
                    sources, force_ocr, lambda d, t: job.update(done=d, total=t))
        finally:
            for source, _ in sources:
                if isinstance(source, str):
                    os.remove(source)
        if not text.strip():
            raise ValueError("No readable text was found.")
        langs = list(dict.fromkeys(lang for lang, _ in speech.segments(text)))
        job.update(text=text, pages=pages, ocr_pages=ocr, languages=langs)

    return start(work)


def voice_settings():
    form = request.form
    try:
        speed = max(-50, min(100, int(form.get("speed", 0))))
    except ValueError:
        speed = 0
    return {
        "language": form.get("language", "auto"),
        "voice": form.get("voice") if form.get("voice") in speech.VOICES else "Female",
        "tone": form.get("tone") if form.get("tone") in speech.TONES else "normal",
        "speed": speed,
    }


@app.post("/sample")
def sample_route():
    text = speech.sample_text(request.form.get("text", "")) or "नमस्ते! यो मेरो आवाज हो। Hello, this is my voice."
    try:
        return Response(speech.synthesize(text, **voice_settings()), mimetype="audio/mpeg")
    except Exception as e:
        app.logger.exception("Sample failed")
        return jsonify(error=str(e) or type(e).__name__), 502


@app.post("/speak")
def speak_route():
    text = request.form.get("text", "")
    settings = voice_settings()
    if not text.strip():
        return jsonify(error="There is no text to read."), 400
    # Keep Nepali letters and vowel signs in the file name; drop only what Windows forbids.
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", request.form.get("name", "")).strip(" .")[:80] or "audio"

    def work(job):
        file = f"{name}-{uuid.uuid4().hex[:6]}.mp3"
        audio = speech.synthesize(text, **settings, progress=lambda d, t: job.update(done=d, total=t))
        with open(os.path.join(OUTPUT, file), "wb") as f:
            f.write(audio)
        job.update(file=file, download=f"{name}.mp3")

    return start(work)


@app.get("/status/<job_id>")
def status(job_id):
    return jsonify(jobs.get(job_id) or abort(404))


@app.get("/audio/<job_id>")
def audio(job_id):
    job = jobs.get(job_id)
    if not job or "file" not in job:
        abort(404)
    return send_file(os.path.join(OUTPUT, job["file"]), mimetype="audio/mpeg",
                     as_attachment="download" in request.args, download_name=job["download"])


if __name__ == "__main__":
    # Only reachable from this computer.
    app.run(host="127.0.0.1", port=5055, threaded=True)
