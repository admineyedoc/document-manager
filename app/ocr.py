"""Local OCR with Tesseract — everything runs on this machine, no network.

Needs the `tesseract` binary and language packs (both are in the Docker image). DM_OCR_LANGS picks the
languages (e.g. "eng+fra"); DM_OCR_ENGINE=none turns OCR off. If Tesseract isn't available, AVAILABLE is
False and scanned documents rely on the AI fallback.
"""
import logging
import os
import shutil

from PIL import Image

log = logging.getLogger(__name__)

OCR_LANGS = os.environ.get("DM_OCR_LANGS", "eng")
# Pages are already read in parallel (DM_WORKERS). Tesseract's own threads on top of that fight over the processor
# and can make a page take many times longer. Tesseract inherits this from the app.
os.environ.setdefault("OMP_THREAD_LIMIT", "1")

try:
    import pytesseract
    _HAS_TESSERACT = shutil.which(os.environ.get("TESSERACT_CMD", "tesseract")) is not None
    if _HAS_TESSERACT and os.environ.get("TESSERACT_CMD"):
        pytesseract.pytesseract.tesseract_cmd = os.environ["TESSERACT_CMD"]
except Exception:
    _HAS_TESSERACT = False


def _pick_engine() -> str | None:
    want = os.environ.get("DM_OCR_ENGINE", "auto").lower()
    if want == "none":
        return None
    if want in ("tesseract", "auto") and _HAS_TESSERACT:
        return "tesseract"
    if want not in ("auto",):
        log.warning("OCR engine %r requested but not available", want)
    return None


ENGINE = _pick_engine()
AVAILABLE = ENGINE is not None
ENGINE_NAME = f"Tesseract ({OCR_LANGS})" if ENGINE else None


# ----------------------------------------------------------------------------- shared layout

def _layout(items) -> str:
    """Group recognized fragments [(top, left, height, text, conf)] into reading-order lines."""
    items = sorted(items, key=lambda i: (i[0], i[1]))
    lines: list[list] = []
    for top, left, h, text, _ in items:
        if lines:
            ltop, lh = lines[-1][0], lines[-1][1]
            if abs(top - ltop) < max(h, lh) * 0.5:
                lines[-1][2].append((left, text))
                continue
        lines.append([top, h, [(left, text)]])
    return "\n".join("  ".join(t for _, t in sorted(frags)) for _, _, frags in lines)


def _mean_conf(items) -> float:
    total = sum(len(i[3]) for i in items) or 1
    return sum(i[4] * len(i[3]) for i in items) / total


# ----------------------------------------------------------------------------- Tesseract

def _tesseract_orientation(img: Image.Image) -> int:
    """CCW degrees (PIL) that make the page upright, from Tesseract's orientation detection (OSD)."""
    try:
        osd = pytesseract.image_to_osd(img, output_type=pytesseract.Output.DICT)
    except pytesseract.TesseractError:
        return 0  # too little text to decide, or osd.traineddata not installed
    if float(osd.get("orientation_conf", 0)) < 1.5:
        return 0
    cw = int(osd.get("rotate", 0)) % 360  # degrees to rotate clockwise
    return (360 - cw) % 360


def _tesseract_words(img: Image.Image):
    """Every recognized word: (its line, left, top, width, height, text, confidence)."""
    d = pytesseract.image_to_data(img, lang=OCR_LANGS, config="--psm 3", output_type=pytesseract.Output.DICT)
    for i, word in enumerate(d["text"]):
        word = (word or "").strip()
        conf = float(d["conf"][i])
        if word and conf >= 0:
            yield ((d["block_num"][i], d["par_num"][i], d["line_num"][i]), d["left"][i], d["top"][i],
                   d["width"][i], d["height"][i], word, conf / 100.0)


def _tesseract_recognize(img: Image.Image):
    W, H = img.size
    lines: dict[tuple, list] = {}
    for key, left, top, _, height, word, conf in _tesseract_words(img):
        lines.setdefault(key, []).append((left, top, height, word, conf))
    items = []
    for words in lines.values():
        words.sort()
        text = " ".join(w[3] for w in words)
        conf = sum(w[4] * len(w[3]) for w in words) / max(sum(len(w[3]) for w in words), 1)
        items.append((min(w[1] for w in words) / H, words[0][0] / W, max(w[2] for w in words) / H, text, conf))
    return items


def _enlarge(img: Image.Image) -> Image.Image:
    if img.width >= 1200:
        return img
    scale = 1200 / img.width  # Tesseract reads small text far better at ~300 dpi
    return img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)


def _tesseract(img: Image.Image) -> tuple[str, float, int]:
    img = _enlarge(img)
    correction = _tesseract_orientation(img)
    if correction:
        img = img.rotate(correction, expand=True)
    items = _tesseract_recognize(img)
    if not items:
        return "", 0.0, correction
    return _layout(items), _mean_conf(items), correction


# ----------------------------------------------------------------------------- public API

def ocr_image(img: Image.Image) -> tuple[str, float]:
    text, conf, _ = ocr_image_oriented(img)
    return text, conf


def ocr_image_oriented(img: Image.Image) -> tuple[str, float, int]:
    """OCR a PIL image, auto-correcting sideways / upside-down pages.
    Returns (text, mean_confidence 0..1, rotation_applied) — rotation is PIL counter-clockwise degrees."""
    if not AVAILABLE:
        return "", 0.0, 0
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    text, conf, correction = _tesseract(img)
    if correction:
        log.info("OCR (%s): page was rotated; corrected by %d°", ENGINE, correction)
    return text, conf, correction


def word_boxes(img: Image.Image) -> list[tuple]:
    """The words on an upright page: (x0, y0, x1, y1, text), as fractions of its width and height."""
    if not AVAILABLE:
        return []
    img = _enlarge(img if img.mode in ("RGB", "L") else img.convert("RGB"))
    W, H = img.size
    return [(x / W, y / H, (x + w) / W, (y + h) / H, text) for _, x, y, w, h, text, _ in _tesseract_words(img)]
