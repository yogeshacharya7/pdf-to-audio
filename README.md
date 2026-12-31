# PDF to Audio

Turns a PDF, pictures (JPG, PNG) or pasted text into an MP3 you can play or download. The language is detected from the text.

1. Double-click `start.bat`. The page opens at http://127.0.0.1:5055
2. Choose a PDF or pictures, or paste text. Check or edit the text, and click **Create audio**.
3. Play it or click **Download MP3**. Copies are also kept in `output/`.

- Scanned pages are read with OCR (English and Nepali).
- Old Nepali fonts (Preeti, Kantipur, Sagarmatha, PCS Nepali, Himali) are converted to Unicode.
- If the text looks wrong, tick **Read PDF pages as images**.
- Upload pages together or one at a time; each new file is added after the last. `=== Page 2 ===` lines mark the pages and are not read aloud.
- Several pages can become one MP3 each (played one after another) or a single MP3.
- Choose from native and multilingual voices (9 can read Nepali) and three tones. **Hear a sample** plays the first lines.
- Speech uses Microsoft Edge's online voices: it needs internet, and the text is sent to Microsoft.

## Render

- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn app:app --workers 1 --threads 8 --timeout 300 --bind 0.0.0.0:$PORT`
  (keep one worker: jobs are held in memory)
- Environment variable: `APP_PASSWORD`. The app stays locked until it is set.
- Uploads are limited to 100 MB and audio is deleted after an hour.
