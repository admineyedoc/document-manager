"""FastAPI app: REST API + static single-page front end."""
import asyncio
import logging
import mimetypes
import os
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import ai, analyze, auth, backup, config, db, extract, ocr, processor, scan, trash, watcher

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("document-manager")
STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_app):
    config.ensure_dirs()
    auth.startup()
    enabled, inbox = watcher.settings_before_db()
    if enabled and (problem := config.write_problem(inbox, "the scanner inbox / DM_WATCH_DIR")):
        log.warning("%s\n  The library still works; only automatic imports from the inbox are affected.", problem)
    db.init()
    processor.recover(watcher.settings()[1])
    trash.recover()
    processor.resume_pending()
    watcher.start()
    backup.start()
    trash.start()
    yield


app = FastAPI(title="Document Manager", version=config.VERSION, lifespan=lifespan)


@app.middleware("http")
async def no_stale_ui(request, call_next):
    """Make browsers revalidate the UI files (cheap 304s via ETag) so updates show up without a hard refresh."""
    response = await call_next(request)
    if not request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


PUBLIC_PATHS = {"/healthz", "/login", "/setup", "/auth.css", "/api/login", "/api/logout", "/api/setup"}


@app.middleware("http")
async def require_login(request, call_next):
    """Browsers get the sign-in page (or the first-launch setup page); scripts may send HTTP Basic auth.
    /healthz stays open for container health checks."""
    path = request.url.path
    if not auth.enabled() or path in PUBLIC_PATHS:
        return await call_next(request)
    if auth.current() is None:
        if path.startswith("/api/") or request.method != "GET":
            return JSONResponse({"detail": "Set an admin password first"}, status_code=401)
        return RedirectResponse(auth.login_url(request, "/setup"), status_code=303)
    session = auth.read_token(request.cookies.get(auth.COOKIE))
    if session:
        response = await call_next(request)
        lifetime = auth.LONG_LIFETIME if session.get("r") else auth.SHORT_LIFETIME
        if session["exp"] - time.time() < lifetime / 2 and auth.read_token(request.cookies.get(auth.COOKIE)):
            # sliding renewal for people who keep using the app (unless the request just changed the password)
            auth.set_cookie(response, request, auth.make_token(bool(session.get("r"))), bool(session.get("r")))
        return response
    header = request.headers.get("authorization", "")
    if header:
        ip = auth.client_ip(request)
        if wait := auth.retry_after(ip):
            return JSONResponse({"detail": auth.too_many_message(wait)}, status_code=429,
                                headers={"Retry-After": str(wait)})
        if await asyncio.to_thread(auth.basic_auth_ok, header):
            return await call_next(request)
        await auth.record_failure(ip)
    if path.startswith("/api/") or request.method != "GET":
        return JSONResponse({"detail": "Login required"}, status_code=401)
    return RedirectResponse(auth.login_url(request), status_code=303)


# ----------------------------------------------------------------------------- sign in / out, setup

class Login(BaseModel):
    username: str = ""
    password: str = ""
    remember: bool = False


class Setup(BaseModel):
    code: str = ""
    username: str = ""
    password: str = ""
    remember: bool = True


class PasswordChange(BaseModel):
    current_password: str = ""
    new_password: str = ""


def _rate_limit(request: Request) -> str:
    ip = auth.client_ip(request)
    if wait := auth.retry_after(ip):
        raise HTTPException(429, auth.too_many_message(wait), headers={"Retry-After": str(wait)})
    return ip


@app.get("/login")
def login_page():
    if not auth.enabled():
        return RedirectResponse("/", status_code=303)
    if auth.current() is None:
        return RedirectResponse("/setup", status_code=303)
    return FileResponse(STATIC / "login.html", media_type="text/html")


@app.get("/setup")
def setup_page():
    if not auth.enabled():
        return RedirectResponse("/", status_code=303)
    if auth.current() is not None:
        return RedirectResponse("/login", status_code=303)
    return FileResponse(STATIC / "setup.html", media_type="text/html")


@app.get("/auth.css")
def auth_css():
    return FileResponse(STATIC / "auth.css", media_type="text/css")


@app.post("/api/setup")
async def setup(body: Setup, request: Request):
    if not auth.enabled():
        raise HTTPException(404, "Sign-in is disabled")
    if auth.current() is not None:
        raise HTTPException(409, "A password has already been set. Sign in instead.")
    ip = _rate_limit(request)
    try:
        await asyncio.to_thread(auth.complete_setup, body.code, body.username.strip(), body.password)
    except PermissionError as e:
        await auth.record_failure(ip)
        log.warning("Wrong setup code from %s", ip)
        raise HTTPException(401, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    auth.clear_failures(ip)
    response = JSONResponse({"ok": True})
    auth.set_cookie(response, request, auth.make_token(body.remember), body.remember)
    return response


@app.post("/api/login")
async def login(body: Login, request: Request):
    if not auth.enabled():
        return {"ok": True}
    if auth.current() is None:
        raise HTTPException(409, "No password has been set yet.")
    ip = _rate_limit(request)
    if not await asyncio.to_thread(auth.check_credentials, body.username.strip(), body.password):
        await auth.record_failure(ip)
        log.warning("Failed sign-in for %r from %s", body.username[:64], ip)
        raise HTTPException(401, "Incorrect username or password.")
    auth.clear_failures(ip)
    response = JSONResponse({"ok": True})
    auth.set_cookie(response, request, auth.make_token(body.remember), body.remember)
    return response


@app.post("/api/logout")
def logout(request: Request):
    response = JSONResponse({"ok": True})
    auth.clear_cookie(response, request)
    return response


@app.post("/api/password")
async def change_password(body: PasswordChange, request: Request):
    if not auth.enabled():
        raise HTTPException(404, "Sign-in is disabled")
    if auth.env_managed():
        raise HTTPException(409, "The password is set by DM_PASSWORD in the compose file. Remove DM_PASSWORD "
                                 "there and restart the container to manage it here.")
    ip = _rate_limit(request)
    try:
        await asyncio.to_thread(auth.change_password, body.current_password, body.new_password)
    except PermissionError as e:
        await auth.record_failure(ip)
        raise HTTPException(400, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    # Every session, this one included, was signed with the old password. Re-issue this browser's cookie.
    remember = auth.remember_flag(request.cookies.get(auth.COOKIE))
    response = JSONResponse({"ok": True})
    auth.set_cookie(response, request, auth.make_token(remember), remember)
    return response


@app.get("/healthz")
def healthz():
    return {"ok": True, "version": config.VERSION, "commit": config.COMMIT}


def _not_in_trash(doc: dict):
    if doc.get("deleted_at"):
        raise HTTPException(409, "This document is in the trash. Restore it first.")


def _doc_or_404(doc_id: int, with_content=False) -> dict:
    doc = db.get_document(doc_id, with_content=with_content)
    if not doc:
        raise HTTPException(404, "Document not found")
    return doc


# ----------------------------------------------------------------------------- upload

@app.post("/api/upload")
async def upload(files: list[UploadFile] = File(...), mode: str = Query("analyze", pattern="^(analyze|asis)$"),
                 combine: bool = False):
    """Upload files. combine=true joins the uploaded images (e.g. phone camera pages) into one PDF document."""
    if combine:
        return {"results": [await _upload_combined(files, mode)]}
    results = []
    allowed = config.PDF_EXTS | config.IMAGE_EXTS
    for f in files:
        name = Path(f.filename or "upload").name
        ext = Path(name).suffix.lower()
        if ext not in allowed:
            results.append({"file": name, "error": f"Unsupported file type '{ext}'"})
            continue
        with tempfile.NamedTemporaryFile(delete=False, dir=config.INCOMING_DIR, suffix=ext) as tmp:
            while chunk := await f.read(1 << 20):
                tmp.write(chunk)
        try:
            doc, dup = processor.ingest(Path(tmp.name), name, mode)
            results.append({"file": name, "id": doc["id"], "duplicate": dup, "document": doc})
        except Exception as e:
            log.exception("Ingest failed for %s", name)
            Path(tmp.name).unlink(missing_ok=True)
            results.append({"file": name, "error": str(e)})
    return {"results": results}


async def _upload_combined(files: list[UploadFile], mode: str) -> dict:
    from datetime import datetime
    name = f"Camera scan {datetime.now():%Y-%m-%d %H%M%S}.pdf"
    temps: list[Path] = []
    try:
        for f in files:
            ext = Path(f.filename or "").suffix.lower()
            if ext not in config.IMAGE_EXTS:
                return {"file": name, "error": f"Only images can be combined ('{f.filename}' isn't one)"}
            with tempfile.NamedTemporaryFile(delete=False, dir=config.INCOMING_DIR, suffix=ext) as tmp:
                while chunk := await f.read(1 << 20):
                    tmp.write(chunk)
            temps.append(Path(tmp.name))
        if not temps:
            return {"file": name, "error": "No pages"}
        pdf = config.INCOMING_DIR / f"combined-{os.getpid()}-{temps[0].stem}.pdf"
        extract.images_to_pdf(temps, pdf)
        doc, dup = processor.ingest(pdf, name, mode)
        return {"file": name, "id": doc["id"], "duplicate": dup, "pages": len(temps), "document": doc}
    except Exception as e:
        log.exception("Combining %d camera pages failed", len(temps))
        return {"file": name, "error": str(e)}
    finally:
        for t in temps:
            t.unlink(missing_ok=True)


# ----------------------------------------------------------------------------- camera scan
# Photos are kept in data/scans while the person checks the crop; saving turns them into one PDF document.

def _scan_error(e: Exception):
    if isinstance(e, FileNotFoundError):
        raise HTTPException(404, str(e))
    if isinstance(e, ValueError):
        raise HTTPException(400, str(e))
    raise e


@app.post("/api/scan/pages")
async def scan_add_page(file: UploadFile = File(...)):
    """Keep one photo for a scan and find the document in it."""
    data = await file.read()
    try:
        token, img = await asyncio.to_thread(scan.store, data)
    except Exception as e:
        raise HTTPException(400, f"Couldn't read that photo ({e})")
    corners, found = await asyncio.to_thread(scan.detect, img)
    return {"token": token, "corners": corners, "found": found, "width": img.width, "height": img.height}


@app.post("/api/scan/locate")
async def scan_locate(file: UploadFile = File(...)):
    """Find the document in a small live-camera frame (nothing is stored)."""
    import io
    from PIL import Image
    data = await file.read()

    def run():
        with Image.open(io.BytesIO(data)) as im:
            return scan.detect(im.convert("RGB"))
    try:
        corners, found = await asyncio.to_thread(run)
    except Exception as e:
        raise HTTPException(400, f"Couldn't read that frame ({e})")
    return {"corners": corners, "found": found}


def _parse_corners(c: str):
    try:
        v = [float(x) for x in c.split(",")]
    except ValueError:
        raise HTTPException(400, "Bad corners")
    if len(v) != 8:
        raise HTTPException(400, "Bad corners")
    return [v[i:i + 2] for i in range(0, 8, 2)]


@app.get("/api/scan/pages/{token}/preview")
async def scan_preview(token: str, c: str = "0,0,1,0,1,1,0,1", filter: str = "document", rotate: int = 0,
                       size: int = Query(900, ge=100, le=2000)):
    corners = _parse_corners(c)

    def run():
        import io
        img = scan.preview(token, corners, filter, rotate, size)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=82)
        return buf.getvalue()
    try:
        jpeg = await asyncio.to_thread(run)
    except Exception as e:
        _scan_error(e)
    return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.delete("/api/scan/pages/{token}")
def scan_discard_page(token: str):
    try:
        scan.discard(token)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


class ScanPage(BaseModel):
    token: str
    corners: list[list[float]] = scan.FULL
    filter: str = "document"
    rotate: int = 0


class ScanSave(BaseModel):
    pages: list[ScanPage]
    mode: str = "analyze"


@app.post("/api/scan/save")
async def scan_save(body: ScanSave):
    """Flatten, clean up and combine the scanned pages into one PDF, then file it like any upload."""
    from datetime import datetime
    if not body.pages:
        raise HTTPException(400, "No pages")
    if len(body.pages) > 100:
        raise HTTPException(400, "A scan can have at most 100 pages")
    if body.mode not in ("analyze", "asis"):
        raise HTTPException(400, "Bad mode")
    name = f"Camera scan {datetime.now():%Y-%m-%d %H%M%S}.pdf"
    temps: list[Path] = []

    def build() -> Path:
        for p in body.pages:
            page = scan.render(scan.load(p.token), p.corners, p.filter, p.rotate)
            tmp = scan.SCANS_DIR / f"page-{p.token}-{len(temps)}.jpg"
            temps.append(tmp)
            page.save(tmp, quality=88)
        pdf = scan.SCANS_DIR / f"combined-{body.pages[0].token}.pdf"
        extract.images_to_pdf(temps, pdf)
        return pdf
    try:
        pdf = await asyncio.to_thread(build)
        doc, dup = await asyncio.to_thread(processor.ingest, pdf, name, body.mode)
    except (FileNotFoundError, ValueError) as e:
        _scan_error(e)
    except Exception as e:
        log.exception("Saving a %d-page camera scan failed", len(body.pages))
        return {"file": name, "error": str(e)}
    finally:
        for t in temps:
            t.unlink(missing_ok=True)
    for p in body.pages:
        scan.discard(p.token)
    return {"file": name, "id": doc["id"], "duplicate": dup, "pages": len(body.pages), "document": doc}


# ----------------------------------------------------------------------------- search & read

@app.get("/api/documents")
def list_documents(
    q: Optional[str] = None, type: Optional[str] = None, correspondent: Optional[str] = None,
    tag: Optional[str] = None, year: Optional[str] = None,
    date_from: Optional[str] = None, date_to: Optional[str] = None,
    min_amount: Optional[float] = None, max_amount: Optional[float] = None,
    status: Optional[str] = None, review: bool = False, in_trash: bool = Query(False, alias="trash"),
    sort: str = Query("relevance"), limit: int = Query(50, le=500), offset: int = 0,
):
    if year:
        date_from, date_to = f"{year}-01-01", f"{year}-12-31"
    if sort == "relevance" and not q:
        sort = "date_desc"
    return db.search(q=q, doc_type=type, correspondent=correspondent, tag=tag, date_from=date_from,
                     date_to=date_to, min_amount=min_amount, max_amount=max_amount, status=status,
                     needs_review=review, sort=sort, limit=limit, offset=offset, trash=in_trash)


@app.get("/api/documents/{doc_id}")
def get_document(doc_id: int):
    doc = _doc_or_404(doc_id, with_content=True)
    doc["ai_usage"] = db.ai_usage_for_document(doc_id)
    return doc


@app.get("/api/documents/{doc_id}/file")
def get_file(doc_id: int, download: bool = False):
    doc = _doc_or_404(doc_id)
    path = processor.abs_path(doc)
    if not path.exists():
        raise HTTPException(404, "File missing on disk")
    media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media, filename=doc["stored_name"],
                        content_disposition_type="attachment" if download else "inline")


@app.get("/api/documents/{doc_id}/thumb")
def get_thumb(doc_id: int):
    p = processor.thumb_path(doc_id)
    if not p.exists():
        raise HTTPException(404, "No thumbnail")
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "no-cache"})


@app.get("/api/facets")
def facets():
    return db.facets() | {"ai_usage": db.ai_usage_summary(), "trash_days": config.TRASH_DAYS}


@app.get("/api/usage")
def usage():
    return db.ai_usage_summary()


# ----------------------------------------------------------------------------- edit

class DocUpdate(BaseModel):
    title: Optional[str] = None
    doc_type: Optional[str] = None
    correspondent: Optional[str] = None
    doc_date: Optional[str] = None
    amount: Optional[float] = None
    account: Optional[str] = None
    tags: Optional[str] = None
    summary: Optional[str] = None
    notes: Optional[str] = None
    filename: Optional[str] = None       # explicit filename override
    auto_rename: bool = True             # re-derive filename from metadata
    clear_amount: bool = False


@app.patch("/api/documents/{doc_id}")
def update_document(doc_id: int, body: DocUpdate):
    doc = _doc_or_404(doc_id)
    _not_in_trash(doc)
    if doc["status"] in ("queued", "processing"):
        raise HTTPException(409, "Document is still being processed")
    data = body.model_dump(exclude_unset=True)
    filename = data.pop("filename", None)
    auto_rename = data.pop("auto_rename", True)
    if data.pop("clear_amount", False):
        data["amount"] = None
    if "doc_type" in data and data["doc_type"] not in analyze.TYPE_LABELS:
        raise HTTPException(400, f"Unknown type. Valid: {', '.join(analyze.TYPE_LABELS)}")
    if data.get("doc_date"):
        import datetime
        try:
            datetime.date.fromisoformat(data["doc_date"])
        except ValueError:
            raise HTTPException(400, "doc_date must be YYYY-MM-DD")
    for k in ("correspondent", "doc_date", "account", "title"):
        if k in data and isinstance(data[k], str):
            data[k] = data[k].strip() or None
    if "tags" in data and data["tags"] is not None:
        data["tags"] = ", ".join(dict.fromkeys(t.strip().lower() for t in data["tags"].split(",") if t.strip()))
    merged = {**doc, **data}
    if filename:
        filename = Path(filename).name
    if filename or auto_rename:
        data.update(processor.file_document(doc_id, processor.abs_path(doc), merged["doc_type"],
                                            merged["correspondent"], merged["doc_date"], merged["amount"],
                                            doc["ext"], filename=filename))
    data["needs_review"] = 0
    db.update_document(doc_id, **data)
    return db.get_document(doc_id, with_content=False)


@app.post("/api/documents/{doc_id}/reprocess")
def reprocess(doc_id: int, mode: str = Query("default", pattern="^(default|local|ai|asis)$")):
    doc = _doc_or_404(doc_id)
    _not_in_trash(doc)
    if doc["status"] in ("queued", "processing"):
        raise HTTPException(409, "Already processing")
    if mode == "ai" and not ai.credentials_available():
        raise HTTPException(400, "No Anthropic credentials found. Set ANTHROPIC_API_KEY or run `ant auth login`.")
    db.update_document(doc_id, status="queued")
    processor.submit(doc_id, None if mode == "default" else mode)
    return {"ok": True}


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: int, permanent: bool = False):
    """Moves the document to the trash; permanent=true deletes it for good (file and details)."""
    _doc_or_404(doc_id)
    try:
        if permanent:
            trash.delete_forever(doc_id)
            return {"ok": True, "deleted": "permanently"}
        doc = trash.move_to_trash(doc_id)
    except trash.TrashError as e:
        raise HTTPException(409, str(e))
    return {"ok": True, "deleted": "trash", "expires_at": trash.expires_at(doc["deleted_at"]).isoformat(timespec="seconds")}


@app.post("/api/documents/{doc_id}/restore")
def restore_document(doc_id: int):
    _doc_or_404(doc_id)
    try:
        return trash.restore(doc_id)
    except trash.TrashError as e:
        raise HTTPException(409, str(e))


@app.post("/api/trash/empty")
def empty_trash():
    return {"deleted": trash.empty()}


# ----------------------------------------------------------------------------- settings & status

class Settings(BaseModel):
    ai_mode: Optional[str] = None
    ai_model: Optional[str] = None
    watch_enabled: Optional[bool] = None
    watch_dir: Optional[str] = None
    backup_enabled: Optional[bool] = None
    backup_time: Optional[str] = None
    backup_keep: Optional[int] = None
    backup_timezone: Optional[str] = None


@app.get("/api/settings")
def get_settings():
    return {
        "ai_mode": processor.ai_mode(),
        "ai_model": processor.ai_model(),
        "ai_models": [{"id": m, "label": label, "price": config.MODEL_PRICING.get(m)}
                      for m, label in config.AI_MODEL_CHOICES],
        "ai_credentials": ai.credentials_available(),
        "local_ocr": ocr.AVAILABLE,
        "ocr_engine": ocr.ENGINE_NAME,
        "doc_types": analyze.TYPE_LABELS,
        "queue": processor.queue_size(),
        "data_dir": str(config.DATA_DIR),
        "watch": watcher.status(),
        "backup": backup.status(),
        "version": config.VERSION,
        "commit": config.COMMIT,
        "auth": {"enabled": auth.enabled(), "env_managed": auth.env_managed(),
                 "username": (auth.current() or {}).get("username")},
    }


@app.put("/api/settings")
def put_settings(body: Settings):
    try:  # validate everything before saving anything
        backup_values = backup.validate(body.backup_enabled, body.backup_time, body.backup_keep, body.backup_timezone)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if body.ai_mode is not None:
        if body.ai_mode not in ("off", "auto", "always"):
            raise HTTPException(400, "ai_mode must be off, auto or always")
        db.set_setting("ai_mode", body.ai_mode)
    if body.ai_model:
        db.set_setting("ai_model", body.ai_model.strip())
    if body.watch_dir is not None and body.watch_dir.strip():
        try:
            folder = watcher.validate_folder(body.watch_dir.strip())
        except (ValueError, OSError) as e:
            raise HTTPException(400, str(e))
        db.set_setting("watch_dir", str(folder))
    if body.watch_enabled is not None:
        db.set_setting("watch_enabled", "1" if body.watch_enabled else "0")
    watcher.wake()
    if backup_values:
        backup.save(backup_values)
    return get_settings()


@app.post("/api/backup/run")
def backup_run():
    return {"result": backup.run_now("manual"), "backup": backup.status()}


@app.post("/api/backup/check")
def backup_check():
    return backup.check()


@app.get("/api/backup/snapshots/{name}")
def backup_download(name: str):
    path = backup.snapshot_path(name)
    if not path:
        raise HTTPException(404, "No such snapshot")
    return FileResponse(path, media_type="application/vnd.sqlite3", filename=name)


@app.get("/api/changes")
def changes():
    """Cheap signature the UI polls to notice documents added by the watch folder."""
    return db.changes()


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")


def run():
    import uvicorn
    config.ensure_dirs()  # fail fast with a readable message before the server starts
    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, log_level="info")


if __name__ == "__main__":
    run()
