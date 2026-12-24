"""Where on the page each of a document's details is written, so the details form can highlight it.

Worked out when someone asks (nothing is stored): the saved values are looked up in the page's words, which come from
the PDF's text, or from local OCR for scanned pages. A value that isn't written on the page (a corrected amount, a
tax year used as a date) is simply not found.
"""
import io
import re
import threading

from PIL import Image

from . import analyze, config, extract, ocr

FIELDS = ("doc_type", "doc_date", "correspondent", "amount", "account")
MAX_PAGES = 10      # details are nearly always near the front
MAX_OCR_PAGES = 3   # OCR takes seconds per page, and someone is waiting
_ocr_turn = threading.Lock()  # one page at a time, so looking around doesn't slow down imports

_MONEY = re.compile(r"-?\d{1,3}(?:,\d{3})+(?:\.\d{2})?(?![\d,]|\.\d)|-?\d+(?:\.\d{2})?(?![\d,]|\.\d)")
_AMOUNT_WORDS = re.compile(r"amount due|total|balance|net pay|amount paid|premium", re.I)
_ACCOUNT_WORDS = re.compile(r"account|acct|policy|member|card|customer", re.I)
_NUMBER = re.compile(r"[Xx*•\d][Xx*•\d\- ]*\d{4}\b")


class Line:
    """One printed line: its text, and which word each part of the text came from."""

    def __init__(self, words: list[tuple]):
        self.words = sorted(words)          # (x0, y0, x1, y1, text), as fractions of the page
        self.text, self.spans = "", []
        for w in self.words:
            if self.text:
                self.text += " "
            self.spans.append((len(self.text), len(self.text) + len(w[4])))
            self.text += w[4]

    def box(self, start: int, end: int) -> list[float]:
        hit = [w for w, (a, b) in zip(self.words, self.spans) if a < end and b > start]
        x0, y0 = min(w[0] for w in hit), min(w[1] for w in hit)
        x1, y1 = max(w[2] for w in hit), max(w[3] for w in hit)
        return [round(v, 4) for v in (x0, y0, x1 - x0, y1 - y0)]


def _lines(words: list[tuple]) -> list[Line]:
    """Words at the same height make one line, however far apart: a label and its amount are often far apart."""
    rows: list[list] = []
    for w in sorted(words, key=lambda w: (w[1] + w[3]) / 2):
        mid, height = (w[1] + w[3]) / 2, w[3] - w[1]
        if rows and abs(mid - rows[-1][0]) < 0.5 * max(height, rows[-1][1]):
            rows[-1][2].append(w)
        else:
            rows.append([mid, height, [w]])
    return [Line(r[2]) for r in rows]


def _ocr_words(img: Image.Image) -> list[tuple]:
    with _ocr_turn:
        return ocr.word_boxes(img)


def _pages(data: bytes):
    """The words of each page, one page at a time (so the OCR of later pages can be skipped)."""
    if not extract.is_pdf(data):
        yield _ocr_words(extract.load_image(data))
        return
    ocr_left = MAX_OCR_PAGES if ocr.AVAILABLE else 0
    with extract.open_pdf(data) as doc:
        for page in list(doc.pages(0, min(MAX_PAGES, doc.page_count))):
            raw = page.get_text("words")
            if sum(len(w[4]) for w in raw) < config.PAGE_TEXT_MIN_CHARS and ocr_left:
                ocr_left -= 1
                yield _ocr_words(Image.open(io.BytesIO(page.get_pixmap(dpi=config.OCR_DPI).tobytes("png"))))
                continue
            W, H = page.rect.width or 1, page.rect.height or 1
            words = []
            for w in raw:
                r = extract.pymupdf.Rect(w[:4]) * page.rotation_matrix  # words come in unrotated coordinates
                words.append((r.x0 / W, r.y0 / H, r.x1 / W, r.y1 / H, w[4]))
            yield words


# Each finder returns (rank, start, end) of the best place on a line, or None. Rank 0 is certain (a label is next to
# it); 1 is used only if no line on the page does better.

def _amount(value: float, line: Line):
    for m in _MONEY.finditer(line.text):
        if abs(abs(float(m.group().replace(",", ""))) - abs(value)) < 0.005:
            return (0 if _AMOUNT_WORDS.search(line.text) else 1), m.start(), m.end()


def _date(value: str, line: Line):
    for kind, pattern in analyze.DATE_PATTERNS:
        for m in pattern.finditer(line.text):
            d = analyze._parse_match(kind, m)
            if d and d.isoformat() == value:
                return (0 if analyze.DATE_LABELS.search(line.text) else 1), m.start(), m.end()


def _account(value: str, line: Line):
    for m in _NUMBER.finditer(line.text):
        if re.sub(r"\D", "", m.group()).endswith(value):
            return (0 if _ACCOUNT_WORDS.search(line.text) else 1), m.start(), m.end()


def _phrase(patterns: list[re.Pattern], line: Line):
    for p in patterns:
        m = p.search(line.text)
        if m:
            return 0, m.start(), m.end()


def _words_pattern(name: str) -> re.Pattern | None:
    """The words of a name in order, whatever punctuation is around them ("Acme Plumbing, L.L.C.")."""
    words = re.findall(r"\w+", name)
    return re.compile(r"(?<!\w)" + r"\W+".join(map(re.escape, words)) + r"(?!\w)", re.I) if words else None


def _finders(doc: dict) -> dict:
    out = {}
    if doc.get("amount") is not None:
        out["amount"] = lambda line: _amount(doc["amount"], line)
    if doc.get("doc_date"):
        out["doc_date"] = lambda line: _date(doc["doc_date"], line)
    if doc.get("account"):
        out["account"] = lambda line: _account(doc["account"], line)
    if doc.get("correspondent"):
        names = [_words_pattern(doc["correspondent"])] + [p for p, n in analyze._KNOWN if n == doc["correspondent"]]
        out["correspondent"] = lambda line: _phrase([p for p in names if p], line)
    label = analyze.TYPE_LABELS.get(doc.get("doc_type") or "other")
    if label and doc.get("doc_type") != "other":
        out["doc_type"] = lambda line: _phrase([_words_pattern(label)], line)
    return out


def find(data: bytes, doc: dict) -> dict:
    """{field: {"page": 0, "box": [x, y, width, height]}}, as fractions of the page; fields not found are left out."""
    todo, found = _finders(doc), {}
    for number, words in enumerate(_pages(data)):
        lines = _lines(words)
        for name, finder in list(todo.items()):
            hits = [(*hit, i) for i, line in enumerate(lines) if (hit := finder(line))]
            if hits:
                rank, start, end, i = min(hits, key=lambda h: (h[0], h[3]))
                found[name] = {"page": number, "box": lines[i].box(start, end)}
                del todo[name]
        if not todo:
            break
    return found
