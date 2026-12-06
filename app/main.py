"""FastAPI app: REST API + static single-page front end."""
import asyncio
import logging
import mimetypes
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import ai, analyze, auth, backup, config, db, extract, lifecycle, ocr, processor, scan, trash, vault, watcher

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
    lifecycle.startup()  # opens the library now, or once someone signs in and unlocks it
    yield


app = FastAPI(title="Document Manager", version=config.VERSION, lifespan=lifespan)


@app.middleware("http")
async def no_stale_ui(request, call_next):
    """Never let browsers or a proxy in front (Cloudflare) keep a copy of the pages, the UI files or API answers
    such as /api/settings, so settings and updates always show their current state. Responses that set their own
    policy (thumbnails, camera-scan previews, document files) keep it."""
    response = await call_next(request)
    if not request.url.path.startswith("/api/") or "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-store"
    return response


PUBLIC_PATHS = {"/healthz", "/login", "/setup", "/auth.css", "/api/login", "/api/logout", "/api/setup",
                "/api/auth/state"}

OPENING_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="refresh" content="2">
<title>Opening · Document Manager</title><link rel="stylesheet" href="/auth.css"></head>
<body><main><div class="card"><h1>{title}</h1><p class="lead">{text}</p></div></main></body></html>"""


def _not_ready_response(request):
    """While the library is being opened (e.g. encrypted for the first time), or if opening failed."""
    info = lifecycle.info()
    if info["phase"] == "error":
        title, text = "The library couldn't be opened", ("Error: " + info.get("error", "") +
                                                          ". See the container log. Sign in again to retry.")
        status = 500
    elif enc := info.get("encrypting"):
        title = "Encrypting your library…"
        text = (f"{enc['done']} of {enc['total']} documents" if enc["step"] == "documents" and enc["total"]
                else f"Step: {enc['step']}") + ". This happens once. The page refreshes by itself."
        status = 503
    else:
        title, text, status = "Opening your library…", "This takes a moment. The page refreshes by itself.", 503
    if request.url.path.startswith("/api/") or request.method != "GET":
        return JSONResponse({"detail": f"{title} {text}", **info}, status_code=status, headers={"Retry-After": "2"})
    from html import escape
    return HTMLResponse(OPENING_PAGE.format(title=escape(title), text=escape(text)), status_code=status)


def _locked_response(request):
    """Signed in, but the server restarted since: the password is needed again to unlock the encryption key."""
    if request.url.path.startswith("/api/") or request.method != "GET":
        return JSONResponse({"detail": "The library is locked. Sign in again to unlock it.", "locked": True},
                            status_code=401)
    return RedirectResponse(auth.login_url(request), status_code=303)


@app.middleware("http")
async def require_login(request, call_next):
    """Browsers get the sign-in page (or the first-launch setup page); scripts may send HTTP Basic auth.
    /healthz stays open for container health checks. The encrypted library is unlocked by signing in."""
    path = request.url.path
    if path in PUBLIC_PATHS:
        return await call_next(request)
    if not auth.enabled():
        return await call_next(request) if lifecycle.ready() else _not_ready_response(request)
    if auth.current() is None:
        if path.startswith("/api/") or request.method != "GET":
            return JSONResponse({"detail": "Set an admin password first"}, status_code=401)
        return RedirectResponse(auth.login_url(request, "/setup"), status_code=303)
    session = auth.read_token(request.cookies.get(auth.COOKIE))
    if session and not vault.unlocked():
        return _locked_response(request)
    if session and not lifecycle.ready():
        return _not_ready_response(request)
    if session:
        if path == "/" and not vault.recovery_key_saved():
            return RedirectResponse("/recovery-key", status_code=303)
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
            if not vault.unlocked() or not lifecycle.ready():
                import base64
                password = base64.b64decode(header[6:]).decode("utf-8").partition(":")[2]
                try:
                    await asyncio.to_thread(lifecycle.unlock, password)
                except vault.NeedRecovery as e:
                    return JSONResponse({"detail": f"{e} Sign in in the browser and enter the recovery key.",
                                         "recovery_needed": True}, status_code=409)
                if not lifecycle.ready():
                    return _not_ready_response(request)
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
    recovery_key: str = ""


class Setup(BaseModel):
    code: str = ""
    username: str = ""
    password: str = ""
    remember: bool = True
    recovery_key: str = ""


class PasswordCheck(BaseModel):
    password: str = ""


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


@app.get("/recovery-key")
def recovery_key_page():
    return FileResponse(STATIC / "recovery.html", media_type="text/html")


@app.get("/api/auth/state")
def auth_state():
    """For the sign-in and setup pages: is the library locked, and does setup need the recovery key?"""
    return {"locked": auth.enabled() and not vault.unlocked(), "encrypted": vault.exists(),
            "recovery_key_required": auth.enabled() and auth.current() is None and auth.recovery_key_required(),
            "phase": lifecycle.phase()}


async def _unlock_after_sign_in(password: str, recovery_key: str, ip: str):
    """Unlock (or, the first time, encrypt) the library with the password just verified."""
    try:
        await asyncio.to_thread(lifecycle.unlock, password, recovery_key.strip() or None)
    except vault.NeedRecovery:
        raise HTTPException(409, "Your password is right, but it doesn't open the library's encryption key (it was "
                                 "changed outside the app, or the key file is missing). Enter your recovery key.")
    except vault.BadRecoveryKey as e:
        await auth.record_failure(ip)
        raise HTTPException(400, str(e))


@app.post("/api/setup")
async def setup(body: Setup, request: Request):
    if not auth.enabled():
        raise HTTPException(404, "Sign-in is disabled")
    if auth.current() is not None:
        raise HTTPException(409, "A password has already been set. Sign in instead.")
    ip = _rate_limit(request)
    try:
        await asyncio.to_thread(auth.complete_setup, body.code, body.username.strip(), body.password,
                                body.recovery_key)
    except PermissionError as e:
        await auth.record_failure(ip)
        log.warning("Wrong setup code or recovery key from %s", ip)
        raise HTTPException(401, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    auth.clear_failures(ip)
    await _unlock_after_sign_in(body.password, "", ip)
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
    if auth.enabled():
        await _unlock_after_sign_in(body.password, body.recovery_key, ip)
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
    return {"ok": True, "version": config.VERSION, "commit": config.COMMIT, "phase": lifecycle.phase()}


# ----------------------------------------------------------------------------- recovery key

@app.get("/api/vault/recovery-key")
def get_recovery_key():
    """Shown once without a password, right after the library is encrypted, until marked as saved."""
    if not vault.exists():
        raise HTTPException(404, "The library isn't encrypted")
    if vault.recovery_key_saved():
        raise HTTPException(403, "Enter your password to see the recovery key.")
    return {"key": vault.recovery_key(), "saved": False}


@app.post("/api/vault/recovery-key")
async def reveal_recovery_key(body: PasswordCheck, request: Request):
    if not vault.exists():
        raise HTTPException(404, "The library isn't encrypted")
    ip = _rate_limit(request)
    creds = auth.current() or {}
    if not await asyncio.to_thread(auth.check_credentials, creds.get("username", ""), body.password):
        await auth.record_failure(ip)
        raise HTTPException(400, "That password is incorrect.")
    auth.clear_failures(ip)
    return {"key": vault.recovery_key(), "saved": vault.recovery_key_saved()}


@app.post("/api/vault/recovery-key/saved")
def recovery_key_saved():
    if vault.exists():
        vault.mark_recovery_key_saved()
    return {"ok": True}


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
        data = await f.read()  # kept in memory: nothing is written to disk until it's encrypted
        try:
            doc, dup = await asyncio.to_thread(processor.ingest, data, name, mode)
            results.append({"file": name, "id": doc["id"], "duplicate": dup, "document": doc})
        except Exception as e:
            log.exception("Ingest failed for %s", vault.shown(name))
            results.append({"file": name, "error": str(e)})
    return {"results": results}


async def _upload_combined(files: list[UploadFile], mode: str) -> dict:
    from datetime import datetime
    name = f"Camera scan {datetime.now():%Y-%m-%d %H%M%S}.pdf"
    images: list[bytes] = []
    try:
        for f in files:
            ext = Path(f.filename or "").suffix.lower()
            if ext not in config.IMAGE_EXTS:
                return {"file": name, "error": f"Only images can be combined ('{f.filename}' isn't one)"}
            images.append(await f.read())
        if not images:
            return {"file": name, "error": "No pages"}
        pdf = await asyncio.to_thread(extract.images_to_pdf, images)
        doc, dup = await asyncio.to_thread(processor.ingest, pdf, name, mode)
        return {"file": name, "id": doc["id"], "duplicate": dup, "pages": len(images), "document": doc}
    except Exception as e:
        log.exception("Combining %d camera pages failed", len(images))
        return {"file": name, "error": str(e)}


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

    def build() -> bytes:
        import io
        pages = []
        for p in body.pages:
            page = scan.render(scan.load(p.token), p.corners, p.filter, p.rotate)
            buf = io.BytesIO()
            page.save(buf, format="JPEG", quality=88)
            pages.append(buf.getvalue())
        return extract.images_to_pdf(pages)
    try:
        pdf = await asyncio.to_thread(build)
        doc, dup = await asyncio.to_thread(processor.ingest, pdf, name, body.mode)
    except (FileNotFoundError, ValueError) as e:
        _scan_error(e)
    except Exception as e:
        log.exception("Saving a %d-page camera scan failed", len(body.pages))
        return {"file": name, "error": str(e)}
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
    media = mimetypes.guess_type(doc["stored_name"] or "")[0] or "application/octet-stream"
    from urllib.parse import quote
    name = doc["stored_name"] or f"document-{doc_id}{doc['ext'] or ''}"
    disposition = "attachment" if download else "inline"
    return Response(vault.read_bytes(path), media_type=media, headers={
        "Content-Disposition": f"{disposition}; filename*=utf-8''{quote(name)}",
        "Cache-Control": "private, no-store"})


@app.get("/api/documents/{doc_id}/thumb")
def get_thumb(doc_id: int):
    p = processor.thumb_path(doc_id)
    if not p.exists():
        raise HTTPException(404, "No thumbnail")
    return Response(vault.read_bytes(p), media_type="image/png", headers={"Cache-Control": "private, no-cache"})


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
    list_fields: Optional[dict[str, bool]] = None


def list_fields() -> dict[str, bool]:
    """Which parts of each document-list row are shown (saved choices over the defaults)."""
    import json
    fields = {k: k not in config.LIST_FIELDS_OFF_BY_DEFAULT for k in config.LIST_FIELDS}
    try:
        saved = json.loads(db.get_setting("list_fields") or "{}")
    except ValueError:
        saved = {}
    fields.update({k: bool(v) for k, v in saved.items() if k in fields})
    return fields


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
        "encryption": vault.status(),
        "list_fields": list_fields(),
        "list_field_labels": config.LIST_FIELDS,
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
    if body.list_fields is not None:
        import json
        unknown = set(body.list_fields) - set(config.LIST_FIELDS)
        if unknown:
            raise HTTPException(400, f"Unknown list fields: {', '.join(sorted(unknown))}")
        db.set_setting("list_fields", json.dumps(list_fields() | body.list_fields))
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
