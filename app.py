import os
import re
import threading
import uuid

from flask import Flask, abort, jsonify, render_template, request, send_file

import extract
import speech

BASE = os.path.dirname(os.path.abspath(__file__))
OUTPUT = os.path.join(BASE, "output")
os.makedirs(OUTPUT, exist_ok=True)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
app.config["MAX_FORM_MEMORY_SIZE"] = 50 * 1024 * 1024
jobs = {}
ALLOWED = (".pdf", ".jpg", ".jpeg", ".png")


def start(work):
    """Run work(job) in the background; the page polls /status/<id>."""
    job_id = uuid.uuid4().hex
    job = jobs[job_id] = {"state": "working", "done": 0, "total": 0}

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
    return render_template("index.html")


@app.post("/extract")
def extract_route():
    files = request.files.getlist("files")
    if not files or not all(f.filename.lower().endswith(ALLOWED) for f in files):
        return jsonify(error="Please choose PDF, JPG or PNG files."), 400
    force_ocr = request.form.get("ocr") == "1"
    sources = [(f.read(), f.filename.rsplit(".", 1)[1].lower()) for f in files]

    def work(job):
        text, pages, ocr = extract.extract(
            sources, force_ocr, lambda d, t: job.update(done=d, total=t))
        if not text.strip():
            raise ValueError("No readable text was found.")
        langs = list(dict.fromkeys(lang for lang, _ in speech.segments(text)))
        job.update(text=text, pages=pages, ocr_pages=ocr, languages=langs)

    return start(work)


@app.post("/speak")
def speak_route():
    text = request.form.get("text", "")
    language = request.form.get("language", "auto")
    gender = "Male" if request.form.get("gender") == "Male" else "Female"
    try:
        speed = max(-50, min(100, int(request.form.get("speed", 0))))
    except ValueError:
        speed = 0
    if not text.strip():
        return jsonify(error="There is no text to read."), 400
    # Keep Nepali letters and vowel signs in the file name; drop only what Windows forbids.
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", request.form.get("name", "")).strip(" .")[:80] or "audio"

    def work(job):
        file = f"{name}-{uuid.uuid4().hex[:6]}.mp3"
        speech.synthesize(text, os.path.join(OUTPUT, file), language, gender, speed,
                          lambda d, t: job.update(done=d, total=t))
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
