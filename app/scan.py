"""Phone-camera scanning: find the page in a photo, flatten it to a rectangle and clean it up — all local (OpenCV).

Flow: the browser sends each photo to /api/scan/pages (kept here as a "scan page" for a day), gets back the
detected corners, lets the person adjust them, previews the result and finally saves all pages as one PDF.
Corners are normalized [x, y] in 0..1, ordered top-left, top-right, bottom-right, bottom-left.
"""
import io
import logging
import re
import secrets
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from . import config, vault

log = logging.getLogger(__name__)

SCANS_DIR = config.DATA_DIR / "scans"   # photos waiting to be saved as a document (not part of the library)
KEEP_SECONDS = 24 * 3600
TOKEN_RE = re.compile(r"[0-9a-f]{32}")
FILTERS = ("document", "gray", "color", "photo")
FULL = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
MAX_SIDE = 3000  # stored/processed size cap; keeps OCR quality and PDF size sensible


# ----------------------------------------------------------------------------- stored scan pages

def _path(token: str) -> Path:
    if not TOKEN_RE.fullmatch(token or ""):
        raise ValueError("Bad scan page id")
    return SCANS_DIR / f"{token}.jpg"


def store(data: bytes) -> tuple[str, Image.Image]:
    """Save an uploaded photo (any format Pillow reads, incl. HEIC) upright as JPEG; returns (token, image)."""
    _cleanup()
    SCANS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    with Image.open(io.BytesIO(data)) as im:
        im.load()
        img = ImageOps.exif_transpose(im).convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    token = secrets.token_hex(16)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    vault.write_bytes(_path(token), buf.getvalue())
    return token, img


def load(token: str) -> Image.Image:
    p = _path(token)
    if not p.exists():
        raise FileNotFoundError("This scanned page has expired; please take it again")
    with Image.open(io.BytesIO(vault.read_bytes(p))) as im:
        return im.convert("RGB")


def discard(token: str):
    _path(token).unlink(missing_ok=True)


def _cleanup():
    if not SCANS_DIR.exists():
        return
    cutoff = time.time() - KEEP_SECONDS
    for p in SCANS_DIR.iterdir():
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
        except OSError:
            pass


# ----------------------------------------------------------------------------- page detection

def _order(pts: np.ndarray) -> np.ndarray:
    """Order 4 points TL, TR, BR, BL."""
    pts = pts.reshape(4, 2).astype(np.float32)
    s, d = pts.sum(1), np.diff(pts, axis=1).ravel()  # x+y, y-x
    return np.array([pts[s.argmin()], pts[d.argmin()], pts[s.argmax()], pts[d.argmax()]], np.float32)


def _quad_from_contour(c, min_area: float):
    area = cv2.contourArea(c)
    if area < min_area:
        return None
    hull = cv2.convexHull(c)
    peri = cv2.arcLength(hull, True)
    for eps in (0.02, 0.03, 0.04, 0.06):
        approx = cv2.approxPolyDP(hull, eps * peri, True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            return approx
        if len(approx) < 4:
            break
    if area > min_area * 1.5:  # a big blob that isn't quite four-sided (torn corner, finger): use its rectangle
        return cv2.boxPoints(cv2.minAreaRect(hull)).reshape(4, 1, 2)
    return None


def _edge_maps(gray: np.ndarray):
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    med = float(np.median(blur))
    edges = cv2.Canny(blur, int(max(10, 0.66 * med)), int(min(255, 1.33 * med)))
    yield cv2.dilate(edges, k, iterations=2)
    yield cv2.dilate(cv2.Canny(blur, 30, 90), k, iterations=2)
    # paper is usually brighter than what it lies on
    _, th = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    yield cv2.morphologyEx(th, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15)))


def _side_support(gray: np.ndarray, quad: np.ndarray) -> float:
    """How convincingly each side of the quad is a real edge: the fraction of points along it where the inside and
    the outside differ in brightness. Paper on a table scores high on every side; a block of text inside a page
    doesn't (between its lines both sides are paper). Returns the weakest side's score."""
    h, w = gray.shape
    centre = quad.mean(0)
    d = max(3.0, 0.01 * max(h, w))
    worst = 1.0
    for a, b in zip(quad, np.roll(quad, -1, 0)):
        edge = b - a
        length = float(np.linalg.norm(edge))
        if length < 1:
            return 0.0
        normal = np.array([-edge[1], edge[0]]) / length
        if np.dot(centre - (a + b) / 2, normal) < 0:
            normal = -normal  # point inward
        ts = np.linspace(0.08, 0.92, max(8, int(length / 3)))
        pts = a + np.outer(ts, edge)
        inner, outer = pts + normal * d, pts - normal * d
        inside_img = (outer[:, 0] >= 0) & (outer[:, 0] <= w - 1) & (outer[:, 1] >= 0) & (outer[:, 1] <= h - 1)
        if not inside_img.any():
            continue  # this side runs along the photo's edge (page partly out of frame)
        ii = np.clip(inner.round().astype(int), 0, [w - 1, h - 1])
        oo = outer[inside_img].round().astype(int)
        diff = np.abs(gray[ii[inside_img, 1], ii[inside_img, 0]].astype(int) - gray[oo[:, 1], oo[:, 0]].astype(int))
        score = float((diff > 10).mean())
        worst = min(worst, score * inside_img.mean() + (1 - inside_img.mean()))
    return worst


def detect(img: Image.Image) -> tuple[list[list[float]], bool]:
    """Find the document in a photo. Returns (corners, found); corners are the whole photo when nothing is found."""
    rgb = np.asarray(img.convert("RGB"))
    h, w = rgb.shape[:2]
    k = 640 / max(h, w)
    small = cv2.resize(rgb, (max(1, round(w * k)), max(1, round(h * k))), interpolation=cv2.INTER_AREA) if k < 1 else rgb
    sh, sw = small.shape[:2]
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    smooth = cv2.GaussianBlur(gray, (5, 5), 0)
    total = sh * sw
    best, best_area = None, 0.0
    for edges in _edge_maps(gray):
        contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(contours, key=cv2.contourArea, reverse=True)[:8]:
            q = _quad_from_contour(c, 0.06 * total)
            if q is None:
                continue
            area = cv2.contourArea(q.astype(np.float32))
            if area > 0.97 * total or area <= best_area:  # 97%+: that's the photo's own border, not a page
                continue
            if _side_support(smooth, _order(q)) >= 0.6:
                best, best_area = q, area
    if best is None:
        return [row[:] for row in FULL], False
    pts = _order(best)
    corners = [[round(float(min(max(x / sw, 0.0), 1.0)), 4), round(float(min(max(y / sh, 0.0), 1.0)), 4)]
               for x, y in pts]
    return corners, True


# ----------------------------------------------------------------------------- flatten & clean up

def valid_corners(corners) -> list[list[float]]:
    try:
        pts = [[float(x), float(y)] for x, y in corners]
    except (TypeError, ValueError):
        raise ValueError("Corners must be four [x, y] pairs")
    if len(pts) != 4 or not all(-0.01 <= v <= 1.01 for p in pts for v in p):
        raise ValueError("Corners must be four [x, y] pairs between 0 and 1")
    return [[min(max(x, 0.0), 1.0), min(max(y, 0.0), 1.0)] for x, y in pts]


def warp(img: Image.Image, corners) -> Image.Image:
    """Cut the page out along the four corners and flatten it to a rectangle."""
    if corners == FULL:
        return img
    rgb = np.asarray(img.convert("RGB"))
    h, w = rgb.shape[:2]
    src = _order(np.array([[x * w, y * h] for x, y in corners], np.float32))
    tl, tr, br, bl = src
    out_w = int(round(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))))
    out_h = int(round(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))))
    if out_w < 20 or out_h < 20:
        raise ValueError("The selected area is too small")
    dst = np.array([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]], np.float32)
    m = cv2.getPerspectiveTransform(src, dst)
    flat = cv2.warpPerspective(rgb, m, (out_w, out_h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    t = max(1, round(0.006 * max(out_w, out_h)))  # trim a sliver so the table doesn't show along the edges
    return Image.fromarray(flat[t:out_h - t, t:out_w - t])


def _background(channel: np.ndarray) -> np.ndarray:
    """Estimate the paper's brightness everywhere (removes shadows and uneven light) by wiping out the text."""
    size = max(channel.shape)
    k = max(3, (size // 120) | 1)
    bg = cv2.dilate(channel, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    return cv2.medianBlur(bg, min(255, max(3, (size // 40) | 1)))


def _flatten_light(channel: np.ndarray) -> np.ndarray:
    bg = _background(channel).astype(np.float32)
    return np.clip(channel.astype(np.float32) / np.maximum(bg, 1) * 255, 0, 255)


def enhance(img: Image.Image, mode: str) -> Image.Image:
    """document: clean white paper with dark text (best for OCR, smallest file); gray: grayscale with even light;
    color: colours kept, paper whitened; photo: untouched."""
    if mode == "photo":
        return img
    rgb = np.asarray(img.convert("RGB"))
    if mode == "color":
        out = np.dstack([_flatten_light(rgb[..., i]) for i in range(3)])
        out = np.clip((out - 20) * (255 / 225), 0, 255)  # a touch more contrast
        return Image.fromarray(out.astype(np.uint8))
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    flat = _flatten_light(gray)
    if mode == "gray":
        out = np.clip((flat - 25) * (255 / 225), 0, 255)
    else:  # document: push paper to white, ink to black, keep anti-aliased edges
        lo, hi = 70.0, 215.0
        out = np.clip((flat - lo) * (255 / (hi - lo)), 0, 255)
    return Image.fromarray(out.astype(np.uint8), "L")


def render(img: Image.Image, corners, mode: str, rotate: int) -> Image.Image:
    """Flatten, clean up and rotate (clockwise degrees, multiple of 90) one page."""
    if mode not in FILTERS:
        raise ValueError(f"Unknown filter '{mode}'")
    page = enhance(warp(img, valid_corners(corners)), mode)
    rotate = int(rotate) % 360
    if rotate % 90:
        raise ValueError("Rotation must be a multiple of 90°")
    if rotate:
        page = page.rotate(-rotate, expand=True)  # PIL rotates counter-clockwise
    return page


def preview(token: str, corners, mode: str, rotate: int, size: int = 900) -> Image.Image:
    img = load(token)
    img.thumbnail((size * 2, size * 2))  # work at a smaller size for speed; filters scale with the image
    page = render(img, corners, mode, rotate)
    page.thumbnail((size, size))
    return page
