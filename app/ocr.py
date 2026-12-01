"""Local OCR with a pluggable engine — everything runs on this machine, no network.

  * Apple Vision (macOS, via pyobjc) — best quality, used automatically on a Mac.
  * Tesseract (Linux / Docker / Windows) — needs the `tesseract` binary and language packs.

Choose with DM_OCR_ENGINE=auto|vision|tesseract|none (default auto) and DM_OCR_LANGS for Tesseract
(e.g. "eng+fra"). If no engine is available, AVAILABLE is False and scanned documents rely on the AI fallback.
"""
import io
import logging
import math
import os
import shutil

from PIL import Image

log = logging.getLogger(__name__)

OCR_LANGS = os.environ.get("DM_OCR_LANGS", "eng")

try:
    import objc
    import Vision
    from Foundation import NSData
    _HAS_VISION = True
except Exception:
    _HAS_VISION = False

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
    if want in ("vision", "auto") and _HAS_VISION:
        return "vision"
    if want in ("tesseract", "auto") and _HAS_TESSERACT:
        return "tesseract"
    if want not in ("auto",):
        log.warning("OCR engine %r requested but not available", want)
    return None


ENGINE = _pick_engine()
AVAILABLE = ENGINE is not None
ENGINE_NAME = {"vision": "Apple Vision", "tesseract": f"Tesseract ({OCR_LANGS})"}.get(ENGINE)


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


# ----------------------------------------------------------------------------- Apple Vision

def _vision_recognize(img: Image.Image):
    """Returns (items, mean_conf, correction). correction = CCW degrees (PIL) that make the text upright,
    voted from each recognized line's corner points."""
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    png = buf.getvalue()
    W, H = img.size
    with objc.autorelease_pool():
        data = NSData.dataWithBytes_length_(png, len(png))
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
        req = Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        req.setUsesLanguageCorrection_(True)
        try:
            req.setAutomaticallyDetectsLanguage_(True)
        except Exception:
            pass
        ok, err = handler.performRequests_error_([req], None)
        if not ok:
            raise RuntimeError(f"Vision OCR failed: {err}")
        items, votes = [], {0: 0, 90: 0, 180: 0, 270: 0}
        for obs in req.results() or []:
            cands = obs.topCandidates_(1)
            if not cands:
                continue
            cand = cands[0]
            text = str(cand.string())
            bb = obs.boundingBox()  # normalized, origin bottom-left
            top = 1.0 - (bb.origin.y + bb.size.height)
            items.append((top, bb.origin.x, bb.size.height, text, float(cand.confidence())))
            tl, tr = obs.topLeft(), obs.topRight()
            ang = math.degrees(math.atan2((tr.y - tl.y) * H, (tr.x - tl.x) * W))
            text_rot = int(round(ang / 90.0)) * 90 % 360
            votes[(360 - text_rot) % 360] += len(text)
    if not items:
        return [], 0.0, 0
    correction = max(votes, key=votes.get)
    if votes[correction] < 0.6 * sum(len(i[3]) for i in items):
        correction = 0
    return items, _mean_conf(items), correction


def _vision(img: Image.Image) -> tuple[str, float, int]:
    items, conf, correction = _vision_recognize(img)
    if correction:
        items, conf, _ = _vision_recognize(img.rotate(correction, expand=True))  # re-read upright
    return _layout(items), conf, correction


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


def _tesseract_recognize(img: Image.Image):
    d = pytesseract.image_to_data(img, lang=OCR_LANGS, config="--psm 3", output_type=pytesseract.Output.DICT)
    W, H = img.size
    lines: dict[tuple, list] = {}
    for i, word in enumerate(d["text"]):
        word = (word or "").strip()
        conf = float(d["conf"][i])
        if not word or conf < 0:
            continue
        key = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
        lines.setdefault(key, []).append((d["left"][i], d["top"][i], d["height"][i], word, conf / 100.0))
    items = []
    for words in lines.values():
        words.sort()
        text = " ".join(w[3] for w in words)
        conf = sum(w[4] * len(w[3]) for w in words) / max(sum(len(w[3]) for w in words), 1)
        items.append((min(w[1] for w in words) / H, words[0][0] / W, max(w[2] for w in words) / H, text, conf))
    return items


def _tesseract(img: Image.Image) -> tuple[str, float, int]:
    if img.width < 1200:  # Tesseract reads small text far better at ~300 dpi
        scale = 1200 / img.width
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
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
    text, conf, correction = (_vision if ENGINE == "vision" else _tesseract)(img)
    if correction:
        log.info("OCR (%s): page was rotated; corrected by %d°", ENGINE, correction)
    return text, conf, correction
