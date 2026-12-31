"""PDF or images -> clean, readable text. Handles normal, scanned and old Nepali-font (Preeti etc.) PDFs."""
import os
import re
from collections import Counter

import npttf2utf
import pymupdf

BASE = os.path.dirname(os.path.abspath(__file__))
TESSDATA = os.path.join(BASE, "tessdata")
OCR_LANGS = "eng+nep"
# Free servers have little memory, so read pages at a lower resolution there.
PDF_DPI, MAX_PIXELS = (200, 2400) if os.environ.get("RENDER") else (300, 3500)

_mapper = npttf2utf.FontMapper(os.path.join(os.path.dirname(npttf2utf.__file__), "map.json"))
# Old Nepali fonts store ASCII letters that only look like Nepali.
LEGACY_FONTS = {
    "preeti": "Preeti",
    "kantipur": "Kantipur",
    "sagarmatha": "Sagarmatha",
    "pcsnepali": "PCS NEPALI",
    "himali": "FONTASY_HIMALI_TT",
}


def _legacy_font(name):
    key = re.sub(r"[^a-z]", "", name.lower())
    return next((v for k, v in LEGACY_FONTS.items() if k in key), None)


def _line_text(line):
    """Join a line's spans, converting old-font runs as a whole."""
    runs = []
    for span in line["spans"]:
        font = _legacy_font(span["font"])
        if runs and runs[-1][0] == font:
            runs[-1][1] += span["text"]
        else:
            runs.append([font, span["text"]])
    return "".join(
        _mapper.map_to_unicode(text, from_font=font) if font and text.strip() else text
        for font, text in runs
    ).strip()


def _is_damaged(blocks):
    """Many PDFs store Nepali with wrong letters behind the correct picture (सुȽर for सुन्दर)."""
    text = "\n".join(l for b in blocks for l in b)
    if text.count("\ufffd") > len(text) * 0.05:
        return True
    words = len(re.findall(r"[\u0900-\u097F]+", text))
    bad = len(re.findall(
        r"[\u0900-\u097F][\u0100-\u02FF\uE000-\uF8FF\uFFFD]"
        r"|[\u0100-\u02FF\uE000-\uF8FF\uFFFD][\u0900-\u097F]"
        r"|\s[\u0901-\u0903\u093E-\u094D]", text))
    return bad > words * 0.02


def _page_blocks(page, textpage=None):
    data = page.get_text("dict", textpage=textpage, sort=True)
    blocks = []
    for block in data["blocks"]:
        if textpage:  # OCR returns separate words without the spaces between them
            lines = [" ".join(s["text"].strip() for s in l["spans"]) for l in block.get("lines", [])]
        else:
            lines = [_line_text(l) for l in block.get("lines", [])]
        lines = [l for l in lines if l]
        if lines:
            blocks.append(lines)
    return blocks


def _join(lines):
    out = lines[0]
    for line in lines[1:]:
        if re.search(r"[a-z]-$", out) and line[0].islower():
            out = out[:-1] + line  # word split across two lines
        else:
            out += " " + line
    return re.sub(r"\s+", " ", out).strip()


MARK = re.compile(r"^=== Page (\d+) ===[ \t]*$", re.M)


def _continues(before, after):
    """A sentence running over a page or block break."""
    return bool(after[:1].islower() and re.search(r"[a-z,;-]$", before))


def split_pages(text):
    """[(page number or None, text)] for text with '=== Page 2 ===' lines in it."""
    bits = MARK.split(text)
    pages = [(None, bits[0].strip())] + [(int(n), t.strip()) for n, t in zip(bits[1::2], bits[2::2])]
    return [(n, t) for n, t in pages if re.search(r"\w", t)]


def without_marks(text):
    """The text as one piece, rejoining sentences that were cut by a page break."""
    if not MARK.search(text):
        return text
    out = ""
    for _, page in split_pages(text):
        if not out:
            out = page
        elif _continues(out, page):
            out = out[:-1] + page if re.search(r"[a-z]-$", out) else f"{out} {page}"
        else:
            out += "\n\n" + page
    return out


def _is_page_number(text):
    return bool(re.fullmatch(r"(page|पृष्ठ)?\s*[-–]?\s*\d{1,4}\s*[-–]?(\s*(of|/)\s*\d{1,4})?", text, re.I))


def _open(source, filetype):
    try:
        if isinstance(source, str):
            doc = pymupdf.open(source, filetype=filetype)
        else:
            doc = pymupdf.open(stream=source, filetype=filetype)
        if not doc.is_pdf:
            doc[0]  # a damaged image only fails when its page is loaded
    except Exception:
        raise ValueError("This file could not be opened. It may be damaged.")
    if doc.needs_pass:
        doc.close()
        raise ValueError("This PDF is password protected. Please remove the password first.")
    return doc


def _ocr_dpi(page, is_pdf):
    if is_pdf:
        return PDF_DPI
    # Photos have no real page size: read them near their own resolution, within sensible limits.
    pixels = max([max(i["width"], i["height"]) for i in page.get_image_info()] or [2000])
    return max(1, round(72 * min(MAX_PIXELS, max(2000, pixels)) / max(page.rect.width, page.rect.height)))


def extract(files, force_ocr=False, progress=lambda done, total: None, first_page=1):
    """Read [(path or bytes, "pdf"/"jpg"/"png")] in order. Return (text, number of pages, number of pages read by OCR)."""
    docs = []
    try:
        for source, filetype in files:
            docs.append(_open(source, filetype))
        total = sum(len(d) for d in docs)
        pages, ocr_pages = [], 0
        for i, page in enumerate(p for d in docs for p in d):
            is_pdf = page.parent.is_pdf
            blocks = [] if force_ocr else _page_blocks(page)
            chars = sum(len(l) for b in blocks for l in b)
            is_image = chars < 20 and (page.get_images() or page.get_drawings())
            if force_ocr or not is_pdf or is_image or _is_damaged(blocks):
                tp = page.get_textpage_ocr(language=OCR_LANGS, dpi=_ocr_dpi(page, is_pdf), full=True, tessdata=TESSDATA)
                ocr_blocks = _page_blocks(page, tp)
                if ocr_blocks:
                    blocks = ocr_blocks
                    ocr_pages += 1
            pages.append([_join(b) for b in blocks])
            pymupdf.TOOLS.store_shrink(100)  # drop cached page images so big files fit in memory
            progress(i + 1, total)
    finally:
        for d in docs:
            d.close()

    # The same first/last block on most pages is a header or footer: don't read it every time.
    edges = Counter()
    norm = lambda s: re.sub(r"\d+", "#", s)
    for p in pages:
        edges.update({norm(b) for b in p[:1] + p[-1:] if len(b) < 120})
    repeated = {t for t, n in edges.items() if len(pages) >= 4 and n > len(pages) / 2}

    out = []
    for number, p in enumerate(pages, first_page):
        paragraphs = []
        for i, block in enumerate(p):
            edge = i in (0, len(p) - 1)
            if edge and (_is_page_number(block) or norm(block) in repeated):
                continue
            if paragraphs and _continues(paragraphs[-1], block):
                paragraphs[-1] = _join([paragraphs[-1], block])
            else:
                paragraphs.append(block)
        if paragraphs:
            mark = [f"=== Page {number} ==="] if len(pages) > 1 or first_page > 1 else []
            out.append("\n\n".join(mark + paragraphs))
    return "\n\n".join(out), len(pages), ocr_pages
