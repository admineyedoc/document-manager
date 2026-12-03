"""Text extraction: embedded PDF text first, local OCR for scanned pages and images."""
import io
import logging
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
from PIL import Image, ImageOps

from . import config, ocr

log = logging.getLogger(__name__)


@dataclass
class Extraction:
    text: str = ""
    pages: int = 0
    method: str = "text"            # text | ocr | mixed
    ocr_confidence: float | None = None
    ocr_pages: int = 0
    page_texts: list[str] = field(default_factory=list)
    rotation: int = 0               # degrees (PIL, counter-clockwise) that made a single image readable
    page_rotations: dict[int, int] = field(default_factory=dict)  # PDF page index -> CCW correction

    @property
    def first_page(self) -> str:
        return self.page_texts[0] if self.page_texts else self.text[:3000]


def load_image(path: Path) -> Image.Image:
    img = Image.open(path)
    img = ImageOps.exif_transpose(img)
    if getattr(img, "n_frames", 1) > 1:
        img.seek(0)
    return img.convert("RGB")


def extract(path: Path) -> Extraction:
    ext = path.suffix.lower()
    if ext in config.PDF_EXTS:
        return _extract_pdf(path)
    return _extract_image(path)


def _extract_image(path: Path) -> Extraction:
    img = load_image(path)
    # Multi-page TIFFs: OCR every frame
    texts, confs, rotation = [], [], 0
    src = Image.open(path)
    n = getattr(src, "n_frames", 1)
    if n == 1:
        t, c, rotation = ocr.ocr_image_oriented(img)
        return Extraction(text=t, pages=1, method="ocr", ocr_confidence=c, ocr_pages=1,
                          page_texts=[t], rotation=rotation)
    for i in range(min(n, config.MAX_OCR_PAGES)):
        if n > 1:
            src.seek(i)
            frame = ImageOps.exif_transpose(src).convert("RGB")
        else:
            frame = img
        t, c = ocr.ocr_image(frame)
        texts.append(t)
        confs.append(c)
    text = "\n\n".join(texts)
    conf = (sum(confs) / len(confs)) if confs else 0.0
    return Extraction(text=text, pages=n, method="ocr", ocr_confidence=conf, ocr_pages=len(texts), page_texts=texts)


def _extract_pdf(path: Path) -> Extraction:
    page_texts, confs, rotations = [], [], {}
    text_pages = ocr_pages = 0
    with pymupdf.open(path) as doc:
        n = doc.page_count
        for i, page in enumerate(doc):
            t = page.get_text("text", sort=True).strip()
            if len(t) >= config.PAGE_TEXT_MIN_CHARS or i >= config.MAX_OCR_PAGES or not ocr.AVAILABLE:
                page_texts.append(t)
                if t:
                    text_pages += 1
                continue
            # Scanned / image-only page -> render & OCR locally
            pix = page.get_pixmap(dpi=config.OCR_DPI)
            img = Image.open(io.BytesIO(pix.tobytes("png")))
            ot, oc, rot = ocr.ocr_image_oriented(img)
            if rot:
                rotations[i] = rot
            # keep whichever is longer (some pages have a tiny text layer plus a scanned body)
            page_texts.append(ot if len(ot) > len(t) else t)
            confs.append(oc)
            ocr_pages += 1
    method = "ocr" if ocr_pages and not text_pages else ("mixed" if ocr_pages else "text")
    return Extraction(
        text="\n\n".join(page_texts),
        pages=n,
        method=method,
        ocr_confidence=(sum(confs) / len(confs)) if confs else None,
        ocr_pages=ocr_pages,
        page_texts=page_texts,
        page_rotations=rotations,
    )


def make_thumbnail(path: Path, out: Path, width=360):
    ext = path.suffix.lower()
    if ext in config.PDF_EXTS:
        with pymupdf.open(path) as doc:
            if doc.page_count == 0:
                return
            page = doc[0]
            zoom = width / max(page.rect.width, 1)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))
            pix.save(str(out))
    else:
        img = load_image(path)
        img.thumbnail((width, width * 2))
        img.save(out, format="PNG")


def straighten_pdf(path: Path, rotations: dict[int, int]):
    """Set /Rotate on scanned pages that OCR found sideways or upside down (lossless)."""
    tmp = path.with_suffix(".tmp.pdf")
    with pymupdf.open(path) as doc:
        for i, ccw in rotations.items():
            page = doc[i]
            page.set_rotation((page.rotation + (360 - ccw)) % 360)  # PDF rotation is clockwise
        doc.save(tmp, garbage=1, deflate=True)
    tmp.replace(path)


def straighten_image(path: Path, angle: int):
    """Rotate a stored image file so it reads upright. Writes a temporary file and swaps it in, so an
    interrupted save can't damage the original."""
    tmp = path.with_name(f"{path.stem}.tmp{path.suffix}")
    with Image.open(path) as im:
        img = ImageOps.exif_transpose(im).rotate(angle, expand=True)
    if path.suffix.lower() in (".jpg", ".jpeg"):
        img.convert("RGB").save(tmp, quality=92)
    else:
        img.save(tmp)
    tmp.replace(path)


def images_to_pdf(paths: list[Path], out: Path, page_width_pt: float = 612.0):
    """Combine photos/scans into one PDF, one image per page (letter width, height follows the photo).
    Photos are upright (EXIF), capped at 3000px and stored as JPEG to keep the file small."""
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    doc = pymupdf.open()
    try:
        for p in paths:
            with Image.open(p) as im:
                img = ImageOps.exif_transpose(im)
                img = img.convert("L") if img.mode in ("L", "LA", "1") else img.convert("RGB")  # keep grayscale small
            img.thumbnail((3000, 3000))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=85, optimize=True)
            w, h = img.size
            page = doc.new_page(width=page_width_pt, height=page_width_pt * h / w)
            page.insert_image(page.rect, stream=buf.getvalue())
        doc.save(out, garbage=3, deflate=True)
    finally:
        doc.close()
