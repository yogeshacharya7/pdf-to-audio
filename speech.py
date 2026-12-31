"""Text -> MP3 with Microsoft Edge's free online voices, picking a voice per language."""
import asyncio
import re

import edge_tts
from langdetect import DetectorFactory, detect

DetectorFactory.seed = 0  # same text always gives the same language

PREFERRED = {
    ("en", "Female"): "en-US-AriaNeural",
    ("en", "Male"): "en-US-AndrewNeural",
    ("es", "Female"): "es-ES-ElviraNeural",
    ("es", "Male"): "es-ES-AlvaroNeural",
    ("fr", "Female"): "fr-FR-DeniseNeural",
    ("fr", "Male"): "fr-FR-HenriNeural",
    ("pt", "Female"): "pt-BR-FranciscaNeural",
    ("pt", "Male"): "pt-BR-AntonioNeural",
    ("ar", "Female"): "ar-SA-ZariyahNeural",
    ("ar", "Male"): "ar-SA-HamedNeural",
    ("zh", "Female"): "zh-CN-XiaoxiaoNeural",
    ("zh", "Male"): "zh-CN-YunxiNeural",
}
# "Female" and "Male" use a native speaker of each language. The others are one fixed voice.
EVERY_LANGUAGE = {
    "Ava": "en-US-AvaMultilingualNeural",
    "Emma": "en-US-EmmaMultilingualNeural",
    "Andrew": "en-US-AndrewMultilingualNeural",
    "Brian": "en-US-BrianMultilingualNeural",
    "William": "en-AU-WilliamMultilingualNeural",
}
HINDI_SPEAKERS = {"Swara": "hi-IN-SwaraNeural", "Madhur": "hi-IN-MadhurNeural"}
VOICES = ("Female", "Male", *EVERY_LANGUAGE, *HINDI_SPEAKERS)
TONES = {"deep": "-20Hz", "normal": "+0Hz", "bright": "+25Hz"}
CHUNK = 600  # small pieces, so even one page is made in parallel
PARALLEL = 4
_voices = None

DEVANAGARI = re.compile(r"[\u0900-\u097F]")
LETTER = re.compile(r"[^\W\d_]")


def _script(text):
    """'deva', 'other', or None when there are no letters (numbers, symbols)."""
    deva = len(DEVANAGARI.findall(text))
    other = len([c for c in LETTER.findall(text) if not DEVANAGARI.match(c)])
    if not deva and not other:
        return None
    return "deva" if deva >= other else "other"


def _detect(text, script):
    try:
        lang = detect(text[:20000]).split("-")[0]
    except Exception:
        lang = ""
    if script == "deva":
        return lang if lang in ("ne", "hi", "mr") else "ne"
    # Short text is often misjudged, so treat it as English.
    return lang if lang and len(text) > 60 else "en"


def segments(text, language="auto"):
    """[(language, text)], so a mixed Nepali/English PDF gets the right voice for each paragraph."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if re.search(r"\w", p)]
    if not paragraphs:
        return []
    if language != "auto":
        return [(language, "\n\n".join(paragraphs))]
    scripts, last = [], None
    for p in paragraphs:
        last = _script(p) or last
        scripts.append(last)
    first = next((s for s in scripts if s), "other")
    scripts = [s or first for s in scripts]
    langs = {
        s: _detect(" ".join(p for p, x in zip(paragraphs, scripts) if x == s), s)
        for s in set(scripts)
    }
    out = []
    for p, s in zip(paragraphs, scripts):
        if out and out[-1][0] == langs[s]:
            out[-1][1] += "\n\n" + p
        else:
            out.append([langs[s], p])
    return [tuple(x) for x in out]


def split_text(text, limit=CHUNK):
    """Cut at sentence ends (including the Nepali danda), never mid-word unless unavoidable."""
    chunks, cur = [], ""
    for piece in re.split(r"(?<=[.!?।॥。！？])\s*(?=\S)|\n+", text):
        while len(piece) > limit:
            cut = piece.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(piece[:cut])
            piece = piece[cut:].strip()
        if cur and len(cur) + len(piece) + 1 > limit:
            chunks.append(cur)
            cur = piece
        else:
            cur = f"{cur}\n{piece}" if cur else piece
    if cur:
        chunks.append(cur)
    return [c for c in chunks if re.search(r"\w", c)]


async def _voice_for(lang, choice):
    global _voices
    if choice in EVERY_LANGUAGE:
        return EVERY_LANGUAGE[choice]
    if choice in HINDI_SPEAKERS and lang in ("ne", "hi", "mr", "en"):
        return HINDI_SPEAKERS[choice]
    gender = "Male" if choice in ("Male", "Madhur") else "Female"
    if (lang, gender) in PREFERRED:
        return PREFERRED[lang, gender]
    if _voices is None:
        _voices = await edge_tts.list_voices()
    match = [v for v in _voices if v["Locale"].split("-")[0] == lang]
    if not match:
        raise ValueError(f"No voice is available for the detected language '{lang}'. Choose one from the list.")
    return next((v for v in match if v["Gender"] == gender), match[0])["ShortName"]


async def _speak(text, voice, rate, pitch):
    for attempt in range(4):
        try:
            audio = bytearray()
            async for part in edge_tts.Communicate(text, voice, rate=rate, pitch=pitch).stream():
                if part["type"] == "audio":
                    audio += part["data"]
            if audio:
                return bytes(audio)
            raise RuntimeError("The voice service returned no audio.")
        except Exception:
            if attempt == 3:
                raise
            await asyncio.sleep(2 ** attempt)


async def _synthesize(text, language, choice, rate, pitch, progress):
    jobs = []
    for lang, seg in segments(text, language):
        voice = await _voice_for(lang, choice)
        jobs += [(chunk, voice) for chunk in split_text(seg)]
    if not jobs:
        raise ValueError("There is no text to read.")
    gate, done = asyncio.Semaphore(PARALLEL), 0

    async def run(chunk, voice):
        nonlocal done
        async with gate:
            audio = await _speak(chunk, voice, rate, pitch)
        done += 1
        progress(done, len(jobs))
        return audio

    tasks = [asyncio.create_task(run(*j)) for j in jobs]
    try:
        parts = await asyncio.gather(*tasks)
    except BaseException:
        for t in tasks:
            t.cancel()
        raise
    # Every part is the same constant-bitrate MP3 format, so they can simply be joined.
    return b"".join(parts)


def synthesize(text, language="auto", voice="Female", tone="normal", speed=0, progress=lambda d, t: None):
    """Return the finished MP3 as bytes."""
    return asyncio.run(_synthesize(text, language, voice, f"{speed:+d}%", TONES[tone], progress))


def sample_text(text, limit=160):
    """The first sentence or two, for trying out a voice."""
    chunks = split_text(text[:2000], limit)
    return chunks[0] if chunks else ""
