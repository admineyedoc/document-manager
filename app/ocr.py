"""Local OCR using Apple's Vision framework (on-device, no network).

Falls back gracefully (returns empty text, AVAILABLE=False) on systems without Vision.
"""
import io
import logging
import math

from PIL import Image

log = logging.getLogger(__name__)

try:
    import objc
    import Vision
    from Foundation import NSData
    AVAILABLE = True
except Exception:  # not macOS / pyobjc missing
    AVAILABLE = False


def _recognize(img: Image.Image):
    """Run Vision text recognition on a PIL image.

    Returns (items, mean_conf, correction) where items = [(top, left, height, text, conf)] in
    normalized image coordinates (top-left origin), and correction is the counter-clockwise rotation
    (0/90/180/270, PIL convention) that would make the text upright, voted from each line's corner points.
    """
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
            # Direction the text baseline runs (y up): 0° upright, 90° rotated CCW, 180° upside down
            tl, tr = obs.topLeft(), obs.topRight()
            ang = math.degrees(math.atan2((tr.y - tl.y) * H, (tr.x - tl.x) * W))
            text_rot = int(round(ang / 90.0)) * 90 % 360
            votes[(360 - text_rot) % 360] += len(text)
    if not items:
        return [], 0.0, 0
    total_chars = sum(len(t) for *_, t, _ in items) or 1
    mean_conf = sum(c * len(t) for *_, t, c in items) / total_chars
    correction = max(votes, key=votes.get)
    if votes[correction] < 0.6 * total_chars:
        correction = 0  # no clear majority -> leave as is
    return items, mean_conf, correction


def _layout(items) -> str:
    """Group recognized fragments into reading-order lines."""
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
    items, conf, correction = _recognize(img)
    if correction:
        # Re-read upright so line grouping / reading order is correct
        items, conf, _ = _recognize(img.rotate(correction, expand=True))
        log.info("OCR: page was rotated; corrected by %d°", correction)
    return _layout(items), conf, correction
