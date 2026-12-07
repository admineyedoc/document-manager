"""Sign-in: an admin password set on first launch, a sign-in page, and signed session cookies.

* The password is stored only as a salted scrypt hash in `auth.json` in the data folder.
* First launch: until a password exists, the app shows a setup page. To stop a stranger who reaches the URL
  first from claiming the app, setup needs a one-time code that is printed in the container log
  (and kept in `setup-code` in the data folder).
* Forgotten password: `python -m app.auth reset` (e.g. via `docker exec`) clears it and prints a new setup code.
* DM_PASSWORD, if set, is the password: it is hashed into auth.json at startup and can't be changed in the app.
* DM_AUTH=off turns sign-in off entirely (only for a machine nobody else can reach). The library is then not
  encrypted, because the password is what unlocks the encryption key (see app/vault.py).

Sessions are stateless: the cookie holds the username and expiry, signed with HMAC-SHA256. The signing key is
derived from a random secret (`session.key`) and the current password hash, so changing the password, resetting
it, or deleting session.key signs everyone out. Scripts can still send an HTTP Basic `Authorization` header;
the server never asks browsers for it.
"""
import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import sys
import threading
import time
from urllib.parse import quote

from . import config, vault

log = logging.getLogger("document-manager.auth")

COOKIE = "dm_session"
SHORT_LIFETIME = 12 * 3600          # "Keep me signed in" unticked: browser-session cookie, 12 h max
LONG_LIFETIME = 30 * 24 * 3600      # ticked: 30 days
MAX_FAILURES = 5                    # failed attempts (sign-in, setup code, current password) per client...
FAILURE_WINDOW = 15 * 60            # ...within this many seconds, then locked out until the oldest ages out
MIN_PASSWORD = 10
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}   # ~32 MiB and ~0.1 s per check
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L

AUTH_FILE = config.DATA_DIR / "auth.json"
SETUP_FILE = config.DATA_DIR / "setup-code"
SECRET_FILE = config.DATA_DIR / "session.key"

_failures: dict[str, list[float]] = {}
_cache: dict = {"stamp": None, "creds": None, "data": None}
_file_lock = threading.RLock()     # read-modify-write of auth.json (also holds 2FA and API tokens, see app/mfa.py)
_keys: dict[str, bytes] = {}
_basic_ok: dict[str, str] = {}      # sha256(header) -> password hash it was checked against
_lock = threading.Lock()


def enabled() -> bool:
    return config.AUTH_MODE != "off"


def env_managed() -> bool:
    return bool(config.AUTH_PASSWORD)


# ----------------------------------------------------------------------------- password storage

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, maxmem=64 * 1024 * 1024, dklen=32, **SCRYPT)
    return f"scrypt${SCRYPT['n']}${SCRYPT['r']}${SCRYPT['p']}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        expected = _unb64(dk)
        got = hashlib.scrypt(password.encode(), salt=_unb64(salt), n=int(n), r=int(r), p=int(p),
                             maxmem=64 * 1024 * 1024, dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, expected)


def _write_private(path, data: bytes):
    """Atomically write a file only its owner can read."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def current() -> dict | None:
    """{"username", "hash"} if a password is set, else None. Re-read when the file changes (e.g. a reset)."""
    _load()
    return _cache["creds"]


def _load():
    try:
        st = AUTH_FILE.stat()
    except FileNotFoundError:
        _cache.update(stamp=None, creds=None, data=None)
        return
    stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
    if _cache["stamp"] != stamp:
        try:
            data = json.loads(AUTH_FILE.read_text())
            creds = {"username": str(data["username"]), "hash": str(data["hash"]),
                     "epoch": int(data.get("session_epoch", 0))}
        except (OSError, ValueError, KeyError):
            log.error("%s is unreadable; sign-in is unavailable until it's fixed or reset "
                      "(python -m app.auth reset).", AUTH_FILE)
            data, creds = {}, {"username": "", "hash": "", "epoch": 0}  # fail closed: nothing verifies against this
        _cache.update(stamp=stamp, creds=creds, data=data)


def data() -> dict:
    """A copy of everything in auth.json (password hash, 2FA, API tokens); {} if no password is set."""
    _load()
    return json.loads(json.dumps(_cache["data"] or {}))


def update(change):
    """Read-modify-write auth.json: change(data) edits the dict in place."""
    with _file_lock:
        _cache["stamp"] = None
        d = data()
        if not d.get("hash"):
            raise RuntimeError("No password is set")
        change(d)
        d["updated"] = int(time.time())
        _write_private(AUTH_FILE, json.dumps(d, indent=2).encode())
        _cache["stamp"] = None


def sign_out_everywhere():
    """Invalidate every session cookie (callers re-issue the current browser's cookie)."""
    update(lambda d: d.__setitem__("session_epoch", int(d.get("session_epoch", 0)) + 1))


def save(username: str, password: str):
    """Set the username and password, keeping 2FA and API tokens."""
    with _file_lock:
        _cache["stamp"] = None
        d = data() if AUTH_FILE.exists() else {}
        d.update(username=username, hash=hash_password(password), updated=int(time.time()))
        _write_private(AUTH_FILE, json.dumps(d, indent=2).encode())
        _cache["stamp"] = None
    SETUP_FILE.unlink(missing_ok=True)


def password_problem(password: str, username: str) -> str | None:
    if len(password) < MIN_PASSWORD:
        return f"Use at least {MIN_PASSWORD} characters."
    if len(password) > 1024:
        return "That password is too long."
    if password.strip().lower() == username.strip().lower():
        return "The password can't be the same as the username."
    return None


def username_problem(username: str) -> str | None:
    if not username or len(username) > 64 or any(c.isspace() or c == ":" for c in username):
        return "Choose a username without spaces or colons (up to 64 characters)."
    return None


# ----------------------------------------------------------------------------- first-launch setup

def setup_code(create: bool = False) -> str | None:
    try:
        return SETUP_FILE.read_text().strip() or None
    except FileNotFoundError:
        if not create:
            return None
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(12))
    code = f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"
    _write_private(SETUP_FILE, code.encode())
    return code


def _normalize_code(code: str) -> str:
    return "".join(c for c in code.upper() if c.isalnum())


def recovery_key_required() -> bool:
    """Setting a password on an already-encrypted library (after a reset) needs the recovery key."""
    return vault.exists() or vault.library_looks_encrypted()


def setup_code_needed(request) -> bool:
    """Whether this visitor must enter the setup code. Not from the home network: a browser on a private address,
    connecting directly or through the NAS's own reverse proxy, may create the account without it. Anything that came
    through Cloudflare, or from a public address, still needs it (Cloudflare sets CF-Connecting-IP itself)."""
    if not config.SETUP_ON_LAN or request.headers.get("cf-connecting-ip") or request.headers.get("cf-ray"):
        return True
    try:
        ip = ipaddress.ip_address(client_ip(request))
    except ValueError:
        return True
    return not (ip.is_private or ip.is_loopback) or ip.is_link_local


def complete_setup(code: str, username: str, password: str, recovery_key: str = "", code_required: bool = True):
    """Set the first password (and, for an encrypted library, re-key it with the recovery key). Raises
    PermissionError for a wrong code or recovery key, ValueError for other problems."""
    with _lock:
        if current():
            raise ValueError("A password has already been set. Sign in instead.")
        expected = setup_code()
        if code_required and (not expected or not hmac.compare_digest(_normalize_code(code).encode(),
                                                                      _normalize_code(expected).encode())):
            raise PermissionError("That setup code isn't right. Copy it from the container log.")
        if problem := username_problem(username) or password_problem(password, username):
            raise ValueError(problem)
        if recovery_key_required():
            if not recovery_key.strip():
                raise ValueError("This library is encrypted. Enter your recovery key to set a new password.")
            try:
                vault.recover(recovery_key, password)
            except vault.BadRecoveryKey as e:
                raise PermissionError(str(e)) from None
            if vault.exists():
                vault.remove_token()  # API tokens from before the reset were deleted with auth.json
        save(username, password)
    log.info("Admin password set; sign-in is now required.")


def change_password(current_password: str, new_password: str):
    """Raises PermissionError if current_password is wrong, ValueError if the new one isn't acceptable."""
    with _lock:
        creds = current()
        if not creds or not verify_password(current_password, creds["hash"]):
            raise PermissionError("Your current password is incorrect.")
        if problem := password_problem(new_password, creds["username"]):
            raise ValueError(problem)
        if vault.unlocked():
            vault.set_password(new_password)  # the library key is re-wrapped first; the old password stops working
        save(creds["username"], new_password)
    log.info("Admin password changed; other sessions are signed out.")


def startup():
    """Called once at server start: apply DM_PASSWORD, or announce the setup code."""
    if not enabled():
        log.warning("DM_AUTH=off: sign-in is disabled. Anyone who can reach this server can read your documents.")
        return
    if config.AUTH_PASSWORD:
        creds = current()
        if not creds or creds["username"] != config.AUTH_USERNAME or not verify_password(config.AUTH_PASSWORD, creds["hash"]):
            first = creds is None
            save(config.AUTH_USERNAME, config.AUTH_PASSWORD)
            if first:
                log.info("Saved the password from DM_PASSWORD (hashed) in %s. You can now remove DM_PASSWORD and "
                         "DM_USERNAME from your compose file; the password keeps working and can then be changed "
                         "in Settings.", AUTH_FILE)
        else:
            log.info("The sign-in password is set by DM_PASSWORD. Remove it from the compose file to manage the "
                     "password in Settings instead.")
        return
    if current():
        SETUP_FILE.unlink(missing_ok=True)
        return
    announce_setup_code(setup_code(create=True))


def announce_setup_code(code: str, out=None):
    bar = "=" * 64
    lines = [bar, "  No admin password is set yet.",
             "  Open Document Manager in your browser to create the admin account.",
             "  From a computer or phone on your home network, no code is needed.",
             "  From anywhere else (e.g. through Cloudflare), enter this setup code:",
             "", f"      Setup code: {code}", "",
             "  The code only works until a password is set.", bar]
    if out:
        print("\n".join(lines), file=out)
    else:
        for line in lines:
            log.warning(line)


# ----------------------------------------------------------------------------- sessions & credentials

def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _secret() -> bytes:
    if env := os.environ.get("DM_SECRET_KEY"):
        return env.encode()
    try:
        return SECRET_FILE.read_bytes()
    except FileNotFoundError:
        pass
    value = secrets.token_bytes(32)
    try:
        fd = os.open(SECRET_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(value)
    except FileExistsError:  # another process won the race
        return SECRET_FILE.read_bytes()
    return value


def _signing_key(creds: dict) -> bytes:
    material = f"{creds['username']}\0{creds['hash']}\0{creds.get('epoch', 0)}"
    if material not in _keys:
        _keys.clear()
        _keys[material] = hmac.new(_secret(), b"session-v2\0" + material.encode(), hashlib.sha256).digest()
    return _keys[material]


def make_token(remember: bool) -> str:
    creds = current()
    now = int(time.time())
    payload = {"u": creds["username"], "iat": now, "r": 1 if remember else 0,
               "exp": now + (LONG_LIFETIME if remember else SHORT_LIFETIME)}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(hmac.new(_signing_key(creds), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_token(token: str | None) -> dict | None:
    """The token's payload if it is genuine, unexpired and for the current password, else None."""
    creds = current()
    if not creds or not creds["hash"] or not token or "." not in token:
        return None
    body, _, sig = token.partition(".")
    expected = _b64(hmac.new(_signing_key(creds), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload = json.loads(_unb64(body))
    except ValueError:
        return None
    if payload.get("u") != creds["username"] or payload.get("exp", 0) < time.time():
        return None
    return payload


def remember_flag(token: str | None) -> bool:
    """The "keep me signed in" choice recorded in a (possibly no longer valid) token; default True."""
    try:
        return bool(json.loads(_unb64((token or "").partition(".")[0])).get("r", 1))
    except ValueError:
        return True


def check_credentials(username: str, password: str) -> bool:
    """Slow (scrypt): call from a worker thread."""
    creds = current()
    if not creds or not creds["hash"]:
        return False
    ok_user = hmac.compare_digest(username.encode(), creds["username"].encode())
    ok_pw = verify_password(password, creds["hash"])
    return ok_user and ok_pw


def basic_auth_ok(header: str) -> bool:
    """HTTP Basic credentials for scripts. Successful checks are cached so scripts don't pay scrypt per request."""
    if header[:6].lower() != "basic ":
        return False
    creds = current()
    if not creds:
        return False
    digest = hashlib.sha256(header.encode()).hexdigest()
    if _basic_ok.get(digest) == creds["hash"]:
        return True
    try:
        user, _, pw = base64.b64decode(header[6:]).decode("utf-8").partition(":")
    except Exception:
        return False
    if check_credentials(user, pw):
        if len(_basic_ok) > 100:
            _basic_ok.clear()
        _basic_ok[digest] = creds["hash"]
        return True
    return False


# ----------------------------------------------------------------------------- request helpers

def _from_proxy(host: str) -> bool:
    """A reverse proxy or tunnel (cloudflared, DSM's reverse proxy) reaches the container from a private address."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


def client_ip(request) -> str:
    """The visitor's address, for the sign-in rate limit. Behind Cloudflare every request arrives from cloudflared,
    so the address Cloudflare reports is used (Cloudflare overwrites CF-Connecting-IP, so visitors can't fake it).
    Forwarding headers are believed only from a proxy on a private network: a client that reaches the app directly
    can't dodge the limit by inventing a new address for each guess. Of X-Forwarded-For, the entry the proxy itself
    added (the last one) is used, not the first one, which the client can write."""
    peer = request.client.host if request.client else "unknown"
    if not _from_proxy(peer):
        return peer
    if cf := request.headers.get("cf-connecting-ip", "").strip():
        return cf
    forwarded = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",") if h.strip()]
    return forwarded[-1] if forwarded else peer


def is_https(request) -> bool:
    return (request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"
            or '"https"' in request.headers.get("cf-visitor", ""))


def set_cookie(response, request, token: str, remember: bool):
    response.set_cookie(COOKIE, token, max_age=LONG_LIFETIME if remember else None, path="/",
                        httponly=True, samesite="lax", secure=is_https(request))


def clear_cookie(response, request):
    response.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax", secure=is_https(request))


def login_url(request, page: str = "/login") -> str:
    target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return page if target == "/" else f"{page}?next={quote(target, safe='')}"


# ----------------------------------------------------------------------------- rate limiting

def retry_after(ip: str) -> int:
    """Seconds until this client may try again (0 = now)."""
    now = time.time()
    recent = [t for t in _failures.get(ip, []) if now - t < FAILURE_WINDOW]
    if recent:
        _failures[ip] = recent
    else:
        _failures.pop(ip, None)
    if len(recent) < MAX_FAILURES:
        return 0
    return int(recent[-MAX_FAILURES] + FAILURE_WINDOW - now) + 1


def too_many_message(wait: int) -> str:
    minutes = max(1, round(wait / 60))
    return f"Too many failed attempts. Try again in {minutes} minute{'s' if minutes > 1 else ''}."


async def record_failure(ip: str):
    _failures.setdefault(ip, []).append(time.time())
    if len(_failures) > 10_000:  # keep memory bounded if something hammers the endpoint
        for k in list(_failures)[:5_000]:
            _failures.pop(k, None)
    await asyncio.sleep(1)  # slows guessing; harmless for a person who mistyped


def clear_failures(ip: str):
    _failures.pop(ip, None)


# ----------------------------------------------------------------------------- command line

def main(argv: list[str]) -> int:
    """python -m app.auth reset        — forget the password (and 2FA, API tokens); print a new setup code
       python -m app.auth disable-2fa  — turn two-factor authentication off (lost phone and recovery codes)
       python -m app.auth status       — show whether a password and 2FA are set"""
    cmd = argv[0] if argv else "status"
    if cmd == "status":
        creds = current()
        if not enabled():
            print("Sign-in is disabled (DM_AUTH=off).")
        elif env_managed():
            print(f"Password set by DM_PASSWORD (username: {config.AUTH_USERNAME}).")
        elif creds:
            from . import mfa
            m = mfa.summary()
            print(f"Password set (username: {creds['username']}). Two-factor: "
                  + (f"on (authenticator app: {'yes' if m['totp'] else 'no'}, passkeys: {len(m['passkeys'])}, "
                     f"recovery codes left: {m['recovery_codes_left']})" if m["enabled"] else "off")
                  + f". API tokens: {len(m['tokens'])}.")
        else:
            print(f"No password yet. Setup code: {setup_code(create=True)}")
        return 0
    if cmd == "disable-2fa":
        if not current():
            print("No password is set.", file=sys.stderr)
            return 1
        from . import mfa
        mfa.disable_all()
        print("Two-factor authentication is off: the password alone signs in again. Turn it back on in Settings.")
        return 0
    if cmd == "reset":
        if env_managed():
            print("The password comes from DM_PASSWORD. Change or remove it in the compose file and restart the "
                  "container instead.", file=sys.stderr)
            return 1
        AUTH_FILE.unlink(missing_ok=True)
        SETUP_FILE.unlink(missing_ok=True)
        print("Password cleared and everyone signed out.\n")
        announce_setup_code(setup_code(create=True), out=sys.stdout)
        print("\nOpen Document Manager in your browser to set a new password. No restart needed.")
        if recovery_key_required():
            print("Your library is encrypted: you'll also need your recovery key.")
        return 0
    print(main.__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    config.ensure_dirs()
    sys.exit(main(sys.argv[1:]))
