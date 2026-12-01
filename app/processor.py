"""Background ingestion pipeline: extract -> analyze locally -> (maybe) AI -> rename & file."""
import hashlib
import logging
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import ai, analyze, asis, config, db, extract

log = logging.getLogger(__name__)
_pool = ThreadPoolExecutor(max_workers=config.WORKERS, thread_name_prefix="dm-worker")


def ai_mode() -> str:
    return db.get_setting("ai_mode", config.DEFAULT_AI_MODE)


def ai_model() -> str:
    return db.get_setting("ai_model", config.DEFAULT_AI_MODEL)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def abs_path(doc: dict) -> Path:
    return config.DATA_DIR / doc["stored_path"]


def thumb_path(doc_id: int) -> Path:
    return config.THUMBS_DIR / f"{doc_id}.png"


# ----------------------------------------------------------------------------- ingest

def ingest(tmp_path: Path, original_name: str, mode: str | None = None) -> tuple[dict, bool]:
    """Register an uploaded file. mode='asis' keeps it unchanged (no analysis/AI/renaming).
    Returns (document, is_duplicate)."""
    sha = sha256_file(tmp_path)
    existing = db.get_by_hash(sha)
    if existing:
        tmp_path.unlink(missing_ok=True)
        return existing, True
    ext = Path(original_name).suffix.lower()
    if ext in (".heic", ".heif"):
        tmp_path, ext = _convert_heic(tmp_path), ".jpg"
    doc_id = db.insert_document(sha256=sha, original_name=original_name, ext=ext,
                                size=tmp_path.stat().st_size, status="queued",
                                import_mode="asis" if mode == "asis" else None)
    rel = Path("incoming") / f"{doc_id}{ext}"
    shutil.move(tmp_path, config.DATA_DIR / rel)
    db.update_document(doc_id, stored_path=str(rel), stored_name=original_name)
    submit(doc_id, "asis" if mode == "asis" else None)
    return db.get_document(doc_id, with_content=False), False


def _convert_heic(path: Path) -> Path:
    """HEIC/HEIF (iPhone photos) -> JPEG. Uses pillow-heif on any OS; falls back to macOS `sips`."""
    out = path.with_suffix(".jpg")
    try:
        from PIL import Image, ImageOps
        import pillow_heif
        pillow_heif.register_heif_opener()
        with Image.open(path) as im:
            ImageOps.exif_transpose(im).convert("RGB").save(out, "JPEG", quality=92)
    except ImportError:
        import subprocess
        if not shutil.which("sips"):
            raise RuntimeError("HEIC support needs the pillow-heif package")
        subprocess.run(["sips", "-s", "format", "jpeg", str(path), "--out", str(out)],
                       check=True, capture_output=True)
    path.unlink(missing_ok=True)
    return out


def submit(doc_id: int, mode_override: str | None = None):
    _pool.submit(_safe_process, doc_id, mode_override)


def resume_pending():
    for doc_id in db.pending_ids():
        db.update_document(doc_id, status="queued")
        submit(doc_id)


# ----------------------------------------------------------------------------- recovery

UPLOAD_TEMP_PREFIXES = ("tmp", "combined-")


def recover(inbox: Path | None = None):
    """Tidy up after the server was stopped mid-work. Runs at startup, before the queue resumes and before
    the watcher or any upload can touch incoming/.
    - Unfinished documents whose file isn't where the database says are reconnected to it.
    - Scanner-inbox files taken out of the inbox but never recorded go back to the inbox, under their
      original name and subfolder, to be imported again.
    - Partial uploads and half-written temporary files are deleted."""
    referenced = db.stored_paths()
    orphans = [p for p in config.INCOMING_DIR.rglob("*")
               if p.is_file() and str(p.relative_to(config.DATA_DIR)) not in referenced]
    hashes: dict[Path, str] = {}

    def sha(p: Path) -> str:
        if p not in hashes:
            hashes[p] = sha256_file(p)
        return hashes[p]

    for doc in db.pending_documents():
        if doc["stored_path"] and abs_path(doc).exists():
            continue
        home = config.INCOMING_DIR / f"{doc['id']}{doc['ext']}"
        found = home if home.exists() else next(
            (p for p in orphans if p.exists() and p.stat().st_size == doc["size"] and sha(p) == doc["sha256"]), None)
        if found is None:
            log.warning("Recovery: file for document #%s is missing; marking it as an error", doc["id"])
            db.update_document(doc["id"], status="error", needs_review=1,
                               error="The file was lost when the server stopped during import. Please add it again.")
            continue
        if found != home:
            shutil.move(found, home)
        db.update_document(doc["id"], stored_path=str(home.relative_to(config.DATA_DIR)),
                           stored_name=doc["original_name"])
        log.info("Recovery: reconnected document #%s to its file", doc["id"])

    for p in orphans:
        if not p.exists():
            continue
        rel = p.relative_to(config.INCOMING_DIR)
        if rel.parts[0].startswith("watch-"):
            if db.get_by_hash(sha(p)):
                p.unlink()  # it was imported after all
            elif inbox and inbox.is_dir():
                inner = Path(*rel.parts[1:]) if len(rel.parts) > 1 else Path(p.name)
                dest = _free_name(inbox / inner)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(p, dest)
                log.info("Recovery: returned interrupted scanner import %s to the inbox", inner)
            else:
                log.warning("Recovery: %s was being imported from the inbox; the inbox isn't available, "
                            "so it stays in %s", p.name, p.parent)
        elif p.name.startswith(UPLOAD_TEMP_PREFIXES) or ".tmp." in p.name:
            p.unlink()
            log.info("Recovery: removed interrupted upload/temporary file %s", rel)
    for d in sorted((d for d in config.INCOMING_DIR.glob("watch-*/**/") if d.is_dir()),
                    key=lambda d: len(d.parts), reverse=True):
        try:
            d.rmdir()  # only empty folders
        except OSError:
            pass
    for p in config.FILES_DIR.rglob("*.tmp.*"):  # half-written straightening of an already-filed document
        if p.is_file() and str(p.relative_to(config.DATA_DIR)) not in referenced:
            p.unlink()


def _free_name(path: Path) -> Path:
    n = 2
    candidate = path
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
        n += 1
    return candidate


def queue_size() -> int:
    return _pool._work_queue.qsize()


# ----------------------------------------------------------------------------- processing

def _safe_process(doc_id: int, mode_override: str | None):
    try:
        process(doc_id, mode_override)
    except Exception as e:
        log.exception("Processing failed for document %s", doc_id)
        db.update_document(doc_id, status="error", error=str(e)[:500], needs_review=1)


def needs_ai(ex: extract.Extraction, a: analyze.Analysis) -> tuple[list[str], bool]:
    """Decide whether local results are too weak. Returns (reasons, want_transcription)."""
    reasons, transcribe = [], False
    if len(ex.text.strip()) < config.MIN_TEXT_CHARS:
        reasons.append("little or no readable text")
        transcribe = True
    elif ex.ocr_confidence is not None and ex.ocr_confidence < config.MIN_OCR_CONFIDENCE:
        reasons.append(f"low OCR confidence ({ex.ocr_confidence:.0%})")
        transcribe = True
    if a.confidence < config.MIN_ANALYSIS_CONFIDENCE:
        reasons.append(f"low local analysis confidence ({a.confidence:.0%})")
    return reasons, transcribe


def _parse_amount(s: str) -> float | None:
    try:
        return float(str(s).replace(",", "").replace("$", "").strip()) if str(s).strip() else None
    except ValueError:
        return None


def process(doc_id: int, mode_override: str | None = None):
    """mode_override: 'local' (never AI), 'ai' (force AI), 'asis' (keep as-is), or None (use settings
    / the mode the document was imported with)."""
    doc = db.get_document(doc_id)
    if not doc:
        return
    db.update_document(doc_id, status="processing", error=None)
    path = abs_path(doc)
    if mode_override == "asis" or (mode_override is None and doc.get("import_mode") == "asis"):
        return process_asis(doc_id, doc, path)
    if mode_override in ("local", "ai"):
        db.update_document(doc_id, import_mode=None)  # explicitly re-analyzed -> normal document now

    ex = extract.extract(path)
    if ex.rotation:
        try:
            extract.straighten_image(path, ex.rotation)
            log.info("Straightened #%s by %d°", doc_id, ex.rotation)
        except Exception:
            log.exception("Could not straighten image %s", doc_id)
    if ex.page_rotations:
        try:
            extract.straighten_pdf(path, ex.page_rotations)
            log.info("Straightened #%s pages %s", doc_id, ex.page_rotations)
        except Exception:
            log.exception("Could not straighten PDF %s", doc_id)
    a = analyze.analyze(ex.text, ex.first_page, db.known_correspondents())
    content, summary = ex.text, None
    confidence = a.confidence
    method = ex.method
    ai_used, ai_reason, error = 0, None, None

    mode = mode_override or ai_mode()
    reasons, transcribe = needs_ai(ex, a)
    if mode == "ai":
        reasons = ["requested by user"] + reasons
    use_ai = mode in ("ai", "always") or (mode == "auto" and reasons)
    if mode == "local" or mode == "off":
        use_ai = False

    if use_ai:
        try:
            r, usage = ai.analyze_document(path, ex.text, transcribe or (mode == "ai" and len(ex.text) < 200), ai_model())
            db.record_ai_usage(doc_id, ok=True, **usage)
            a.doc_type = r["doc_type"] if r["doc_type"] in analyze.TYPE_LABELS else a.doc_type
            a.correspondent = r["correspondent"].strip() or a.correspondent
            if r["document_date"].strip():
                a.doc_date = r["document_date"].strip()[:10]
            amt = _parse_amount(r["total_amount"])
            a.amount = amt if amt is not None else a.amount
            a.account = (r["account_last4"].strip()[-4:] or a.account) if r["account_last4"] else a.account
            a.title = r["title"].strip() or analyze.make_title(a.doc_type, a.correspondent, a.doc_date)
            a.tags = analyze.make_tags(a.doc_type, a.doc_date, [t for t in r["tags"] if t])
            summary = r["summary"].strip() or None
            if r["transcription"] and len(r["transcription"]) > len(content.strip()):
                content = r["transcription"]
            confidence = max(confidence, 0.9)
            ai_used, ai_reason = 1, "; ".join(reasons) or mode
            method += "+ai"
        except ai.AIResultError as e:
            db.record_ai_usage(doc_id, ok=False, **e.usage)
            error = f"AI analysis failed: {e}"
            log.warning(error)
        except ai.AIUnavailable as e:
            error = f"AI help wanted ({'; '.join(reasons)}) but unavailable: {e}"
            log.warning(error)
        except Exception as e:
            error = f"AI analysis failed: {e}"
            log.exception("AI analysis failed for %s", doc_id)

    review = int(confidence < config.MIN_ANALYSIS_CONFIDENCE or bool(error) or not content.strip())
    fields = dict(
        pages=ex.pages, title=a.title, doc_type=a.doc_type, correspondent=a.correspondent,
        doc_date=a.doc_date, amount=a.amount, account=a.account, tags=", ".join(a.tags),
        summary=summary, content=content, method=method, confidence=confidence,
        ocr_confidence=ex.ocr_confidence, ai_used=ai_used, ai_reason=ai_reason,
        needs_review=review, error=error,
    )
    fields.update(file_document(doc_id, path, a.doc_type, a.correspondent, a.doc_date, a.amount, doc["ext"]))
    try:
        extract.make_thumbnail(config.DATA_DIR / fields["stored_path"], thumb_path(doc_id))
    except Exception:
        log.exception("Thumbnail failed for %s", doc_id)
    db.update_document(doc_id, status="done", **fields)
    log.info("Processed #%s -> %s (%s, conf %.2f%s)", doc_id, fields["stored_name"], method, confidence,
             ", AI" if ai_used else "")


def file_document(doc_id: int, current: Path, doc_type, correspondent, doc_date, amount, ext,
                  filename: str | None = None) -> dict:
    """Move the file to files/<year>/<descriptive-name>, avoiding collisions. Returns stored_* fields."""
    name = filename or analyze.make_filename(doc_type, correspondent, doc_date, amount, ext)
    if not name.lower().endswith(ext):
        name += ext
    folder = Path("files") / (doc_date[:4] if doc_date else "undated")
    (config.DATA_DIR / folder).mkdir(parents=True, exist_ok=True)
    stem, suffix = Path(name).stem, Path(name).suffix
    rel, n = folder / name, 2
    while True:
        target = config.DATA_DIR / rel
        if target.resolve() == current.resolve():
            break
        if not target.exists() and not db.name_taken(str(rel), doc_id):
            # Record the new location before moving, so after an interrupted stop recover() finds the
            # file either at the recorded path or still at incoming/<id><ext>.
            db.update_document(doc_id, stored_path=str(rel), stored_name=rel.name)
            try:
                shutil.move(current, target)
            except Exception:
                db.update_document(doc_id, stored_path=str(current.relative_to(config.DATA_DIR)),
                                   stored_name=current.name)
                raise
            break
        rel = folder / f"{stem}_{n}{suffix}"
        n += 1
    _prune_empty(current.parent)
    return {"stored_name": rel.name, "stored_path": str(rel)}


def _prune_empty(folder: Path):
    try:
        if folder.parent == config.FILES_DIR and folder.exists() and not any(folder.iterdir()):
            folder.rmdir()
    except OSError:
        pass


def process_asis(doc_id: int, doc: dict, path: Path):
    """Index an already-processed document without changing it: no AI, no rename, no straightening."""
    ex = extract.extract(path)  # text for search; OCR (local) only for pages without a text layer
    fields = asis.build(path, doc["original_name"], ex.text, ex.first_page, db.known_correspondents())
    fields.update(pages=ex.pages, content=ex.text, method=ex.method, ocr_confidence=ex.ocr_confidence,
                  ai_used=0, ai_reason=None, error=None, import_mode="asis")
    fields.update(file_document(doc_id, path, fields["doc_type"], fields["correspondent"], fields["doc_date"],
                                fields["amount"], doc["ext"], filename=doc["original_name"]))
    try:
        extract.make_thumbnail(config.DATA_DIR / fields["stored_path"], thumb_path(doc_id))
    except Exception:
        log.exception("Thumbnail failed for %s", doc_id)
    db.update_document(doc_id, status="done", **fields)
    log.info("Imported as-is #%s -> %s", doc_id, fields["stored_path"])
