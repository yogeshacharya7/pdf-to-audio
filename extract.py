"""PDF or images -> clean, readable text. Handles normal, scanned and old Nepali-font (Preeti etc.) PDFs."""
import json
import os
import re
import sys
from collections import Counter

import npttf2utf
import pymupdf

from pages import continues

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


def _page_blocks(page):
    data = page.get_text("dict", sort=True)
    blocks = []
    for block in data["blocks"]:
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


def _is_page_number(text):
    text = re.sub(r"[|।॥\s]", "", text)  # a line drawn beside the number is read as a bar
    return bool(re.fullmatch(r"((page|पृष्ठ)?[-–]?\d{1,4}[-–]?((of|/)\d{1,4})?)?", text, re.I))


BULLET = re.compile(r"^(?:[•●▪*+०o]|५०?)\s+(?=[^\W\d])")
LIST_ITEM = re.compile(r"^(?:[•●▪*+]|[०o५]०?\s|\d{1,3}[.)])")


def _tidy_ocr(page, textpage):
    """OCR gives one block per printed line. Rebuild sentences and fix what it commonly misreads."""
    # A printed line arrives in pieces: put pieces at the same height back together, left to right.
    rows = []
    for block in page.get_text("dict", textpage=textpage, sort=True)["blocks"]:
        for line in block.get("lines", []):
            # Words also come without the spaces between them.
            text = " ".join(s["text"].strip() for s in line["spans"]).strip()
            x0, y0, x1, y1 = line["bbox"]
            if not text:
                continue
            if rows and min(y1, rows[-1]["y1"]) - max(y0, rows[-1]["y0"]) > 0.5 * min(y1 - y0, rows[-1]["y1"] - rows[-1]["y0"]):
                row = rows[-1]
                row["y0"], row["y1"] = min(y0, row["y0"]), max(y1, row["y1"])
                row["pieces"].append((x0, x1, text))
            else:
                rows.append({"y0": y0, "y1": y1, "pieces": [(x0, x1, text)]})
    lines = []
    for row in rows:
        text = re.sub(r"\s+", " ", " ".join(t for _, _, t in sorted(row["pieces"])))
        if re.search(r"[\u0900-\u097F]", text) and not _is_page_number(text):
            text = re.sub(r"\s*\|(?=\s|$)", " ।", text)
        lines.append((text, max(x1 for _, x1, _ in row["pieces"])))
    if not lines:
        return []
    # Round bullets are read as the digit ० (or ५), which would be spoken as a number.
    bullets = sum(bool(re.match(r"[०•]\s+[^\W\d]", t)) for t, _ in lines) >= 2
    margin = max(right for _, right in lines)
    out, wraps = [], False
    for text, right in lines:
        item = bool(LIST_ITEM.match(text))
        if bullets:
            text = BULLET.sub("", text)
        if out and wraps and not item and not _is_page_number(text):
            out[-1].append(text)
        else:
            out.append([text])
        # A full-width line without an ending carries on in the next one; table rows end in a number.
        wraps = right > margin * 0.85 and not re.search(r"[।॥.?!:|\d=–-]$", text) and not _is_page_number(text)
    return out


def _open(source, filetype):
    try:
        doc = pymupdf.open(source, filetype=filetype)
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
    """Read [(path, "pdf"/"jpg"/"png")] in order. Return (text, number of pages, number of pages read by OCR)."""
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
                ocr_blocks = _tidy_ocr(page, tp)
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
            if paragraphs and continues(paragraphs[-1], block):
                paragraphs[-1] = _join([paragraphs[-1], block])
            else:
                paragraphs.append(block)
        if paragraphs:
            mark = [f"=== Page {number} ==="] if len(pages) > 1 or first_page > 1 else []
            out.append("\n\n".join(mark + paragraphs))
    return "\n\n".join(out), len(pages), ocr_pages


def main():
    """Run by app.py as a separate process: a job on stdin, one line of JSON on stdout per update."""
    if hasattr(os, "nice"):
        os.nice(10)  # let the web page answer first
    job = json.load(sys.stdin)
    out = os.fdopen(os.dup(1), "w", encoding="ascii")
    os.dup2(2, 1)  # anything the libraries print must not mix with our lines

    def send(**data):
        out.write(json.dumps(data) + "\n")
        out.flush()

    try:
        text, pages, ocr = extract(job["files"], job["force_ocr"], lambda d, t: send(done=d, total=t), job["first_page"])
        send(text=text, pages=pages, ocr_pages=ocr)
    except ValueError as e:
        send(error=str(e))


if __name__ == "__main__":
    main()
