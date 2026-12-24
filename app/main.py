"""FastAPI app: REST API + static single-page front end."""
import asyncio
import hashlib
import hmac
import json
import logging
import re
import mimetypes
import time
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import UploadFile as StarletteUpload
from pydantic import BaseModel

from . import ai, analyze, auth, backup, config, db, extract, folders, lifecycle, mfa, ocr, places, processor, scan, trash, vault, watcher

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


app = FastAPI(title="Document Manager by bah software", version=config.VERSION, lifespan=lifespan)


@app.middleware("http")
async def no_stale_ui(request, call_next):
    """Never let browsers or a proxy in front (Cloudflare) keep a copy of the pages, the UI files or API answers
    such as /api/settings, so settings and updates always show their current state. Responses that set their own
    policy (thumbnails, camera-scan previews, document files) keep it."""
    response = await call_next(request)
    if not request.url.path.startswith("/api/") or "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-store"
    return response


# Content-Security-Policy for every page: only the app's own scripts run (plus, on the sign-in, setup and
# recovery-key pages, their own inline script, allowed by its hash). If text from a document ever slipped into a
# page as HTML, the browser would refuse to run it. Inline style attributes are allowed (the UI sets a few).
CSP_BASE = ("default-src 'self'; script-src 'self'{hashes}; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; frame-src 'self'; "
            "worker-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
            "frame-ancestors 'self'")
CSP_DEFAULT = CSP_BASE.format(hashes="")


PUBLIC_PATHS = {"/healthz", "/login", "/setup", "/auth.css", "/webauthn.js", "/logo-mark.svg", "/apple-touch-icon.png",
                "/manifest.webmanifest", "/sw.js", "/icon-192.png", "/icon-512.png", "/icon-maskable-512.png",
                "/share", "/api/login", "/api/logout", "/api/setup", "/api/auth/state"}

OPENING_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="refresh" content="2">
<title>Opening · Document Manager</title><link rel="icon" type="image/svg+xml" href="/logo-mark.svg">
<link rel="stylesheet" href="/auth.css"></head>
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
    request.state.via = None
    session = auth.read_token(request.cookies.get(auth.COOKIE))
    if session and not vault.unlocked():
        return _locked_response(request)
    if session and not lifecycle.ready():
        return _not_ready_response(request)
    if session:
        request.state.via = "session"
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
        if header[:7].lower() == "bearer ":
            token = header[7:].strip()
            if mfa.check_token(token):
                if not vault.unlocked() and not await asyncio.to_thread(mfa.unlock_with_token, token):
                    if vault.exists():
                        return JSONResponse({"detail": "The library is locked and this token can't unlock it. "
                                                       "Sign in in the browser."}, status_code=401)
                    return _locked_response(request)
                if not lifecycle.ready():
                    lifecycle.open_library()
                    if not lifecycle.ready():
                        return _not_ready_response(request)
                request.state.via = "token"
                return await call_next(request)
            await auth.record_failure(ip)
            return JSONResponse({"detail": "That API token isn't valid (revoked?)."}, status_code=401)
        if mfa.enabled() and header[:6].lower() == "basic ":
            return JSONResponse({"detail": "Two-factor authentication is on, so the password alone can't be used "
                                           "here. Create an API token in Settings → Sign-in and send it as "
                                           "'Authorization: Bearer <token>'."}, status_code=401)
        if await asyncio.to_thread(auth.basic_auth_ok, header):
            request.state.via = "basic"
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


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")         # files are only ever what their type says
    h.setdefault("X-Frame-Options", "SAMEORIGIN")              # no framing by other sites (clickjacking)
    h.setdefault("Referrer-Policy", "same-origin")             # addresses/searches don't leak to other sites
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    h.setdefault("Permissions-Policy", "geolocation=(), microphone=(), payment=(), usb=()")
    if h.get("content-type", "").startswith("text/html"):
        h.setdefault("Content-Security-Policy", CSP_DEFAULT)
    return response


class PublicBodyLimit:
    """Requests that anyone can send before signing in (sign-in, setup) are tiny; refuse big ones before they're
    read, so nobody can tie up memory without a password. /share checks the session before it reads anything."""
    LIMIT = 64 * 1024
    PATHS = {"/api/login", "/api/setup", "/api/logout"}

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] not in self.PATHS:
            return await self.app(scope, receive, send)
        length = dict(scope["headers"]).get(b"content-length", b"")
        if length.isdigit() and int(length) > self.LIMIT:
            return await JSONResponse({"detail": "Request too large."}, status_code=413)(scope, receive, send)
        seen = 0

        async def limited():
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            return {"type": "http.disconnect"} if seen > self.LIMIT else message
        return await self.app(scope, limited, send)


app.add_middleware(PublicBodyLimit)  # added last, so it runs first


# ----------------------------------------------------------------------------- sign in / out, setup

class Login(BaseModel):
    username: str = ""
    password: str = ""
    remember: bool = False
    recovery_key: str = ""
    code: str = ""                       # 2FA: authenticator or recovery code
    passkey: Optional[dict] = None       # 2FA: WebAuthn assertion (PublicKeyCredential JSON)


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


# Pages link their CSS/JS as e.g. /app.js?v=<version>, so after an update every browser and any cache in between
# (Cloudflare caches .js and .css by default) fetches the new files instead of serving old ones.
# The tag changes with every release but doesn't reveal which release it is (the sign-in page is public).
ASSET_TAG = hmac.new(auth._secret(), f"{config.VERSION}-{config.COMMIT}".encode(), hashlib.sha256).hexdigest()[:12] \
    if config.VERSION != "dev" else str(int(time.time()))
_pages: dict[str, tuple[str, str]] = {}
_INLINE_SCRIPT = re.compile(r"<script>(.*?)</script>", re.S)


def _page(name: str) -> HTMLResponse:
    """A page with its asset tag filled in, and a CSP that allows exactly its own inline script (by hash)."""
    if name not in _pages or config.VERSION == "dev":
        html = (STATIC / name).read_text().replace("__V__", ASSET_TAG)
        import base64
        hashes = "".join(f" 'sha256-{base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()}'"
                         for s in _INLINE_SCRIPT.findall(html))
        _pages[name] = (html, CSP_BASE.format(hashes=hashes))
    html, csp = _pages[name]
    return HTMLResponse(html, headers={"Content-Security-Policy": csp})


@app.get("/")
@app.get("/index.html")
def index_page():
    return _page("index.html")


@app.get("/manifest.webmanifest")
def web_manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.post("/share")
async def share_target(request: Request):
    """Files shared to the installed app from another Android app. Normally the service worker (sw.js) catches this
    request and keeps the files until the page uploads them; this only runs when it couldn't (e.g. just after the app
    was installed). Public in the middleware, so it checks the session itself, before reading the upload, and never
    answers with JSON."""
    signed_in = not auth.enabled() or bool(auth.read_token(request.cookies.get(auth.COOKIE)))
    if not signed_in or not vault.unlocked() or not lifecycle.ready():
        return RedirectResponse("/?shared=lost", status_code=303)
    form = await request.form(max_files=50)
    files = [f for f in form.getlist("files") if isinstance(f, StarletteUpload)]  # what request.form() returns
    if not files:
        return RedirectResponse("/?shared=none", status_code=303)
    results = (await upload(files, mode="analyze", combine=False))["results"]
    added = sum(1 for r in results if r.get("id") and not r.get("duplicate"))
    return RedirectResponse(f"/?shared=server{added}", status_code=303)


@app.get("/login")
def login_page():
    if not auth.enabled():
        return RedirectResponse("/", status_code=303)
    if auth.current() is None:
        return RedirectResponse("/setup", status_code=303)
    return _page("login.html")


@app.get("/setup")
def setup_page():
    if not auth.enabled():
        return RedirectResponse("/", status_code=303)
    if auth.current() is not None:
        return RedirectResponse("/login", status_code=303)
    return _page("setup.html")


@app.get("/webauthn.js")
def webauthn_js():
    return FileResponse(STATIC / "webauthn.js", media_type="text/javascript")


@app.get("/auth.css")
def auth_css():
    return FileResponse(STATIC / "auth.css", media_type="text/css")


@app.get("/recovery-key")
def recovery_key_page():
    return _page("recovery.html")


@app.get("/api/auth/state")
def auth_state(request: Request):
    """For the sign-in and setup pages: is the library locked, does setup need the code or the recovery key?"""
    setting_up = auth.enabled() and auth.current() is None
    return {"locked": auth.enabled() and not vault.unlocked(), "encrypted": vault.exists(),
            "recovery_key_required": setting_up and auth.recovery_key_required(),
            "setup_code_required": setting_up and auth.setup_code_needed(request),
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
                                body.recovery_key, auth.setup_code_needed(request))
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
    if mfa.enabled():
        # The password is right; the second factor is checked in the same request (the page sends the password
        # again with the code), so nothing is unlocked or issued until both are right.
        rp_id, origin = webauthn_site(request)
        ok = False
        if body.passkey:
            ok = await asyncio.to_thread(mfa.verify_passkey, body.passkey, rp_id, origin)
        elif body.code.strip():
            ok = await asyncio.to_thread(mfa.verify_code, body.code)
        if not ok:
            if body.passkey or body.code.strip():
                await auth.record_failure(ip)
                log.warning("Wrong second factor for %r from %s", body.username[:64], ip)
            s = mfa.summary()
            return JSONResponse({
                "detail": ("That code isn't right." if body.code.strip() else
                           "The passkey wasn't accepted." if body.passkey else "Enter your two-factor code."),
                "mfa_required": True, "totp": s["totp"],
                "passkey_options": json.loads(mfa.authentication_options(rp_id) or "null"),
            }, status_code=401)
    if auth.enabled():
        await _unlock_after_sign_in(body.password, body.recovery_key, ip)
    auth.clear_failures(ip)
    response = JSONResponse({"ok": True})
    auth.set_cookie(response, request, auth.make_token(body.remember), body.remember)
    return response


def webauthn_site(request: Request) -> tuple[str, str]:
    """(relying-party id, origin) for passkeys: the host name the browser used, e.g. docs.example.com."""
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost"
    host = host.split(",")[0].strip()
    rp_id = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    return rp_id.strip("[]"), f"{'https' if auth.is_https(request) else 'http'}://{host}"


# ----------------------------------------------------------------------------- two-factor & API tokens
# Changing these needs a signed-in browser (not an API token) and, for anything that weakens or adds access,
# the current password again.

class SecurityAction(BaseModel):
    password: str = ""
    code: str = ""
    name: str = ""
    credential: Optional[dict] = None


def _browser_only(request: Request,
                  message: str = "Change sign-in security from the browser, signed in with your password."):
    if getattr(request.state, "via", None) != "session":
        raise HTTPException(403, message)


async def _confirm_password(request: Request, password: str):
    ip = _rate_limit(request)
    creds = auth.current() or {}
    if not await asyncio.to_thread(auth.check_credentials, creds.get("username", ""), password):
        await auth.record_failure(ip)
        raise HTTPException(400, "That password is incorrect.")
    auth.clear_failures(ip)


def _signed_out_others(request: Request, payload: dict) -> JSONResponse:
    """After turning a second factor on: sign out every other session, keep this browser signed in."""
    auth.sign_out_everywhere()
    remember = auth.remember_flag(request.cookies.get(auth.COOKIE))
    response = JSONResponse(payload)
    auth.set_cookie(response, request, auth.make_token(remember), remember)
    return response


@app.get("/api/security")
def security_status(request: Request):
    _browser_only(request)
    return mfa.summary() | {"site": webauthn_site(request)[0], "env_managed": auth.env_managed()}


@app.post("/api/security/totp/begin")
async def totp_begin(body: SecurityAction, request: Request):
    _browser_only(request)
    await _confirm_password(request, body.password)
    return mfa.begin_totp((auth.current() or {}).get("username", "admin"))


@app.post("/api/security/totp/confirm")
async def totp_confirm(body: SecurityAction, request: Request):
    _browser_only(request)
    ip = _rate_limit(request)
    try:
        codes = mfa.confirm_totp(body.code)
    except PermissionError as e:
        await auth.record_failure(ip)
        raise HTTPException(400, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    log.info("Two-factor: authenticator app turned on")
    return _signed_out_others(request, {"ok": True, "recovery_codes": codes})


@app.post("/api/security/totp/remove")
async def totp_remove(body: SecurityAction, request: Request):
    _browser_only(request)
    await _confirm_password(request, body.password)
    mfa.remove_totp()
    log.info("Two-factor: authenticator app removed")
    return {"ok": True}


@app.post("/api/security/passkeys/begin")
async def passkey_begin(body: SecurityAction, request: Request):
    _browser_only(request)
    await _confirm_password(request, body.password)
    rp_id, _ = webauthn_site(request)
    return json.loads(mfa.registration_options(rp_id, (auth.current() or {}).get("username", "admin")))


@app.post("/api/security/passkeys/finish")
async def passkey_finish(body: SecurityAction, request: Request):
    _browser_only(request)
    rp_id, origin = webauthn_site(request)
    try:
        codes = mfa.finish_registration(body.credential or {}, rp_id, origin, body.name)
    except PermissionError as e:
        raise HTTPException(400, str(e))
    log.info("Two-factor: passkey added")
    return _signed_out_others(request, {"ok": True, "recovery_codes": codes})


@app.post("/api/security/passkeys/{passkey_id}/remove")
async def passkey_remove(passkey_id: str, body: SecurityAction, request: Request):
    _browser_only(request)
    await _confirm_password(request, body.password)
    try:
        mfa.remove_passkey(passkey_id)
    except KeyError:
        raise HTTPException(404, "No such passkey")
    log.info("Two-factor: passkey removed")
    return {"ok": True}


@app.post("/api/security/recovery-codes")
async def recovery_codes(body: SecurityAction, request: Request):
    _browser_only(request)
    await _confirm_password(request, body.password)
    try:
        return {"recovery_codes": mfa.regenerate_recovery_codes()}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/security/tokens")
async def token_create(body: SecurityAction, request: Request):
    _browser_only(request)
    await _confirm_password(request, body.password)
    token = mfa.create_token(body.name)
    log.info("API token created")
    return {"token": token}


@app.post("/api/security/tokens/{token_id}/revoke")
def token_revoke(token_id: str, request: Request):
    _browser_only(request)
    try:
        mfa.revoke_token(token_id)
    except KeyError:
        raise HTTPException(404, "No such token")
    log.info("API token revoked")
    return {"ok": True}


@app.post("/api/logout")
def logout(request: Request):
    response = JSONResponse({"ok": True})
    auth.clear_cookie(response, request)
    return response


@app.post("/api/password")
async def change_password(body: PasswordChange, request: Request):
    _browser_only(request)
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
def healthz(request: Request):
    """Open to anyone for container health checks, so it says only "ok". The version and state are shown to the
    container itself (docker exec, the image's HEALTHCHECK) and to a signed-in browser; Settings also shows them."""
    peer = request.client.host if request.client else ""
    proxied = any(request.headers.get(h) for h in ("x-forwarded-for", "x-real-ip", "forwarded",
                                                   "x-forwarded-proto", "x-forwarded-host", "cf-connecting-ip"))
    local = peer in ("127.0.0.1", "::1") and not proxied
    if not local and not (auth.enabled() and auth.read_token(request.cookies.get(auth.COOKIE))):
        return {"ok": True}
    return {"ok": True, "version": config.VERSION, "commit": config.COMMIT, "phase": lifecycle.phase()}


# ----------------------------------------------------------------------------- recovery key

@app.get("/api/vault/recovery-key")
def get_recovery_key(request: Request):
    if getattr(request.state, "via", None) == "token":
        raise HTTPException(403, "API tokens can't read the recovery key.")
    """Shown once without a password, right after the library is encrypted, until marked as saved."""
    if not vault.exists():
        raise HTTPException(404, "The library isn't encrypted")
    if vault.recovery_key_saved():
        raise HTTPException(403, "Enter your password to see the recovery key.")
    return {"key": vault.recovery_key(), "saved": False}


@app.post("/api/vault/recovery-key")
async def reveal_recovery_key(body: PasswordCheck, request: Request):
    _browser_only(request)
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
                 combine: bool = False, folder: Optional[str] = None):
    """Upload files. combine=true joins the uploaded images (e.g. phone camera pages) into one PDF document.
    folder: list the new documents under that sidebar folder."""
    if folder and folder not in folders.names():
        raise HTTPException(400, f"No folder named \u201c{folder}\u201d")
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
            doc, dup = await asyncio.to_thread(processor.ingest, data, name, mode, folder_name=folder or None)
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
    source: Optional[str] = Query(None, alias="folder"),
    sort: str = Query("relevance"), limit: int = Query(50, le=500), offset: int = 0,
    ids_only: bool = Query(False, alias="ids"), unfiled: bool = False,
):
    """ids=true: just the ids of every match, unpaged ({"ids": [...]}), for "select all".
    unfiled=true: only documents not in a sidebar folder (All documents)."""
    if year:
        date_from, date_to = f"{year}-01-01", f"{year}-12-31"
    if sort == "relevance" and not q:
        sort = "date_desc"
    return db.search(q=q, doc_type=type, correspondent=correspondent, tag=tag, date_from=date_from,
                     date_to=date_to, min_amount=min_amount, max_amount=max_amount, status=status,
                     needs_review=review, source=source, sort=sort, limit=limit, offset=offset, trash=in_trash,
                     ids_only=ids_only, unfiled=unfiled)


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


@lru_cache(maxsize=4)
def _file_bytes(path: str, version: str) -> bytes:
    """Decrypted file of a document being previewed page by page (version: its updated_at, so edits miss)."""
    return vault.read_bytes(Path(path))


@app.get("/api/documents/{doc_id}/page/{index}")
def get_page(doc_id: int, index: int, w: int = Query(1000, ge=200, le=2400)):
    """A PDF page as an image: the preview on phones, whose browsers block or can't scroll a PDF in a frame."""
    doc = _doc_or_404(doc_id)
    path = processor.abs_path(doc)
    if not path.exists():
        raise HTTPException(404, "File missing on disk")
    data = _file_bytes(str(path), doc["updated_at"])
    if not extract.is_pdf(data):
        raise HTTPException(415, "Not a PDF")
    jpeg = extract.render_page(data, index, w)
    if jpeg is None:
        raise HTTPException(404, "No such page")
    return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "private, no-cache"})


@lru_cache(maxsize=64)
def _places(path: str, version: str, details: tuple) -> dict:
    """version: the document's updated_at. details: the values to look for, so any edit is looked up afresh."""
    return places.find(_file_bytes(path, version), dict(details))


@app.get("/api/documents/{doc_id}/places")
def get_places(doc_id: int):
    """Where each detail is written on the page, to highlight it next to the form. Can take a few seconds for a
    scan (its words are read again with local OCR), so the page asks only when someone selects a field."""
    doc = _doc_or_404(doc_id)
    if doc["status"] in ("queued", "processing"):
        raise HTTPException(409, "Document is still being processed")
    path = processor.abs_path(doc)
    if not path.exists():
        raise HTTPException(404, "File missing on disk")
    return _places(str(path), doc["updated_at"], tuple((k, doc[k]) for k in places.FIELDS))


@app.get("/api/documents/{doc_id}/thumb")
def get_thumb(doc_id: int):
    p = processor.thumb_path(doc_id)
    if not p.exists():
        raise HTTPException(404, "No thumbnail")
    return Response(vault.read_bytes(p), media_type="image/png", headers={"Cache-Control": "private, no-cache"})


@app.get("/api/facets")
def facets():
    return db.facets() | {"folders": folders.listing(), "trash_days": config.TRASH_DAYS}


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


def _apply_edit(doc: dict, data: dict, filename: str | None = None, auto_rename: bool = True) -> dict:
    """Validate and save edits to a document's details (re-filing it under a new name when they change it).
    Shared by the document form and bulk actions."""
    _not_in_trash(doc)
    if doc["status"] in ("queued", "processing"):
        raise HTTPException(409, "Document is still being processed")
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
        data["tags"] = analyze.join_tags(data["tags"])
    merged = {**doc, **data}
    if filename:
        filename = Path(filename).name
    if filename or auto_rename:
        data.update(processor.file_document(doc["id"], processor.abs_path(doc), merged["doc_type"],
                                            merged["correspondent"], merged["doc_date"], merged["amount"],
                                            doc["ext"], filename=filename))
    data["needs_review"] = 0
    db.update_document(doc["id"], **data)
    return db.get_document(doc["id"], with_content=False)


@app.patch("/api/documents/{doc_id}")
def update_document(doc_id: int, body: DocUpdate):
    doc = _doc_or_404(doc_id)
    data = body.model_dump(exclude_unset=True)
    filename = data.pop("filename", None)
    auto_rename = data.pop("auto_rename", True)
    return _apply_edit(doc, data, filename, auto_rename)


class Bulk(BaseModel):
    ids: list[int]
    action: str
    value: Optional[str] = None


BULK_ACTIONS = {"add_tags", "remove_tags", "set_type", "set_correspondent", "set_folder", "reprocess", "trash", "restore",
                "delete_forever"}


@app.post("/api/documents/bulk")
def bulk(body: Bulk):
    """One action on many documents. Each is done on its own: documents it can't apply to (still processing,
    in the trash, ...) are skipped and listed with the reason, and the rest go ahead."""
    if body.action not in BULK_ACTIONS:
        raise HTTPException(400, f"Unknown action. Valid: {', '.join(sorted(BULK_ACTIONS))}")
    ids = list(dict.fromkeys(body.ids))
    if not ids or len(ids) > 5000:
        raise HTTPException(400, "Select between 1 and 5000 documents")
    value = (body.value or "").strip()
    tags = analyze.split_tags(value)
    if body.action in ("add_tags", "remove_tags") and not tags:
        raise HTTPException(400, "Enter at least one tag")
    if body.action == "set_folder" and value and value not in folders.names():
        raise HTTPException(400, f"No folder named \u201c{value}\u201d")
    if body.action == "set_type" and value not in analyze.TYPE_LABELS:
        raise HTTPException(400, f"Unknown type. Valid: {', '.join(analyze.TYPE_LABELS)}")
    if body.action == "reprocess" and value == "ai" and not ai.credentials_available():
        raise HTTPException(400, ai.NO_KEY)
    done, skipped = 0, []
    for doc_id in ids:
        doc = db.get_document(doc_id, with_content=False)
        try:
            if not doc:
                raise HTTPException(404, "Document not found")
            if body.action == "add_tags":
                _apply_edit(doc, {"tags": analyze.join_tags(doc["tags"], tags)}, auto_rename=False)
            elif body.action == "remove_tags":
                _apply_edit(doc, {"tags": analyze.join_tags([t for t in analyze.split_tags(doc["tags"]) if t not in tags])},
                            auto_rename=False)
            elif body.action in ("set_type", "set_correspondent"):
                field = "doc_type" if body.action == "set_type" else "correspondent"
                # as-is documents keep their names; others are renamed from their (new) details, as in the form
                _apply_edit(doc, {field: value}, auto_rename=doc.get("import_mode") != "asis")
            elif body.action == "set_folder":
                # Only which sidebar folder it's listed under: the file stays where it is in the library.
                _not_in_trash(doc)
                db.update_document(doc_id, source=value or None)
            elif body.action == "reprocess":
                _not_in_trash(doc)
                if doc["status"] in ("queued", "processing"):
                    raise HTTPException(409, "Already processing")
                db.update_document(doc_id, status="queued")
                processor.submit(doc_id, value if value in ("local", "ai", "asis") else None)
            elif body.action == "trash":
                if doc.get("deleted_at"):
                    raise HTTPException(409, "Already in the trash")
                trash.move_to_trash(doc_id)
            elif body.action == "restore":
                if not doc.get("deleted_at"):
                    raise HTTPException(409, "Not in the trash")
                trash.restore(doc_id)
            elif body.action == "delete_forever":
                if not doc.get("deleted_at"):
                    raise HTTPException(409, "Move it to the trash first")
                trash.delete_forever(doc_id)
            done += 1
        except HTTPException as e:
            skipped.append({"id": doc_id, "reason": str(e.detail)})
        except trash.TrashError as e:
            skipped.append({"id": doc_id, "reason": str(e)})
        except Exception as e:
            log.exception("Bulk %s failed for document %s", body.action, doc_id)
            skipped.append({"id": doc_id, "reason": str(e)})
    return {"done": done, "skipped": skipped}


@app.post("/api/documents/{doc_id}/reprocess")
def reprocess(doc_id: int, mode: str = Query("default", pattern="^(default|local|ai|asis)$")):
    doc = _doc_or_404(doc_id)
    _not_in_trash(doc)
    if doc["status"] in ("queued", "processing"):
        raise HTTPException(409, "Already processing")
    if mode == "ai" and not ai.credentials_available():
        raise HTTPException(400, ai.NO_KEY)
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
    watch_folders: Optional[list[dict]] = None
    backup_enabled: Optional[bool] = None
    backup_time: Optional[str] = None
    backup_keep: Optional[int] = None
    backup_timezone: Optional[str] = None
    list_fields: Optional[dict[str, bool]] = None


def list_fields() -> dict[str, bool]:
    """Which parts of each document-list row are shown (saved choices over the defaults)."""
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
        "ai_key": {"source": ai.key_source(), "masked": ai.masked_key()},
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
                 "username": (auth.current() or {}).get("username"), "mfa": mfa.enabled(),
                 "tokens": len(auth.data().get("tokens", []))},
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
    watch = inbox = None
    try:
        if body.watch_folders is not None:
            new_inbox = Path(body.watch_dir.strip()).expanduser() if (body.watch_dir or "").strip() else None
            watch = watcher.validate_folders(body.watch_folders, new_inbox)
        if body.watch_dir is not None and body.watch_dir.strip():
            inbox = watcher.validate_folder(body.watch_dir.strip(), watch)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))
    if inbox is not None:
        db.set_setting("watch_dir", str(inbox))
    if watch is not None:
        before = {f["path"]: f["name"] for f in watcher.extra_folders()}
        for f in watch:  # same folder, new name: its documents move to the new name's view
            old = before.get(f["path"])
            if old and old != f["name"] and not any(o["name"] == old for o in watch):
                db.rename_source(old, f["name"])
                watcher.rename_status(old, f["name"])
        db.set_setting("watch_folders", json.dumps(watch))
    if body.ai_mode is not None:
        if body.ai_mode not in ("off", "auto", "always"):
            raise HTTPException(400, "ai_mode must be off, auto or always")
        db.set_setting("ai_mode", body.ai_mode)
    if body.ai_model:
        db.set_setting("ai_model", body.ai_model.strip())
    if body.watch_enabled is not None:
        db.set_setting("watch_enabled", "1" if body.watch_enabled else "0")
    if body.list_fields is not None:
        unknown = set(body.list_fields) - set(config.LIST_FIELDS)
        if unknown:
            raise HTTPException(400, f"Unknown list fields: {', '.join(sorted(unknown))}")
        db.set_setting("list_fields", json.dumps(list_fields() | body.list_fields))
    watcher.wake()
    if backup_values:
        backup.save(backup_values)
    return get_settings()


class FolderName(BaseModel):
    name: str
    new_name: Optional[str] = None


@app.post("/api/doc-folders")
def create_doc_folder(body: FolderName):
    """A folder made in the app (a sidebar view), not tied to a watched share."""
    try:
        return {"name": folders.create(body.name), "folders": folders.listing()}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/doc-folders/rename")
def rename_doc_folder(body: FolderName):
    try:
        return {"name": folders.rename(body.name, body.new_name or ""), "folders": folders.listing()}
    except KeyError:
        raise HTTPException(404, "No such folder")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/doc-folders/delete")
def delete_doc_folder(body: FolderName):
    try:
        return {"documents": folders.delete(body.name), "folders": folders.listing()}
    except KeyError:
        raise HTTPException(404, "No such folder")
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.get("/api/folders")
def browse_folders(path: Optional[str] = None):
    """Subfolders of a folder on the mounted NAS, for the folder picker in Settings."""
    try:
        return watcher.browse(path)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))


class NewFolder(BaseModel):
    parent: str
    name: str


@app.post("/api/folders")
def new_folder(body: NewFolder):
    try:
        return {"path": watcher.make_folder(body.parent, body.name)}
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))


class AIKey(BaseModel):
    api_key: str = ""


@app.post("/api/settings/ai-key")
async def save_ai_key(body: AIKey, request: Request):
    """Save the Anthropic API key in the (encrypted) database, after checking it works. The key never comes back
    to the browser: Settings shows only its first and last characters."""
    _browser_only(request, "Manage the API key from Settings in the browser.")
    if ai.key_source() == "env":
        raise HTTPException(409, "The key is set by ANTHROPIC_API_KEY in the compose file. Remove it there and "
                                 "restart the container to manage the key here.")
    key = "".join(body.api_key.split())
    if not 20 <= len(key) <= 300:
        raise HTTPException(400, "That doesn't look like an API key. Copy it from the Claude Console (sk-ant-…).")
    if problem := await asyncio.to_thread(ai.check_key, key):
        raise HTTPException(400, problem)
    db.set_setting(ai.KEY_SETTING, key)
    log.info("Anthropic API key saved in Settings.")
    return {"source": ai.key_source(), "masked": ai.masked_key()}


@app.post("/api/settings/ai-key/remove")
def remove_ai_key(request: Request):
    _browser_only(request, "Manage the API key from Settings in the browser.")
    db.set_setting(ai.KEY_SETTING, "")
    log.info("Anthropic API key removed from Settings.")
    return {"source": ai.key_source(), "masked": ai.masked_key()}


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
    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, log_level="info",
                server_header=False)  # don't announce the server software


if __name__ == "__main__":
    run()
