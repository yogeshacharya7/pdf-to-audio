"""The '=== Page 2 ===' lines that mark pages in the text."""
import re

MARK = re.compile(r"^=== Page (\d+) ===[ \t]*$", re.M)


def continues(before, after):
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
        elif continues(out, page):
            out = out[:-1] + page if re.search(r"[a-z]-$", out) else f"{out} {page}"
        else:
            out += "\n\n" + page
    return out
