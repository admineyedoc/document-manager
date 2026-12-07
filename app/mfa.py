"""Two-factor sign-in for the admin account, and API tokens for scripts.

Second factors (either one satisfies 2FA):
* Authenticator app: TOTP (RFC 6238; SHA-1, 6 digits, 30 s), set up from a QR code. A code can't be used twice.
* Passkeys / security keys (WebAuthn): Face ID, Touch ID, Windows Hello, YubiKey... A passkey belongs to the host
  name it was created on (e.g. docs.example.com) and needs HTTPS (or localhost).
* Recovery codes: 10 one-time codes, created when 2FA is turned on, for when the phone or key is lost.

API tokens: once 2FA is on, the password alone (HTTP Basic) no longer gets in, so scripts use a named token sent as
`Authorization: Bearer dmt_...`. Only a hash is kept. A token can also unlock the encrypted library after a restart
(it has its own wrapping of the library key in vault.json), and it can't change sign-in or security settings.

Everything lives in auth.json next to the password hash, because it's needed before the library is unlocked.
"""
import base64
import hashlib
import hmac
import json
import secrets
import struct
import threading
import time
from urllib.parse import quote

from . import auth, vault

ISSUER = "Document Manager"
TOTP_STEP = 30
TOTP_DIGITS = 6
RECOVERY_CODES = 10
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
TOKEN_PREFIX = "dmt_"
CHALLENGE_SECONDS = 300

_pending: dict = {}                       # TOTP secret waiting for its first code
_challenges: dict[bytes, tuple[str, float]] = {}   # WebAuthn challenge -> (purpose, expiry)
_token_seen: dict[str, float] = {}        # token id -> last use (written to auth.json at most hourly)
_lock = threading.Lock()


def _now() -> int:
    return int(time.time())


def _mfa(d: dict | None = None) -> dict:
    return (d if d is not None else auth.data()).get("mfa") or {}


def enabled() -> bool:
    m = _mfa()
    return bool(m.get("totp")) or bool(m.get("passkeys"))


def summary() -> dict:
    d = auth.data()
    m = _mfa(d)
    return {
        "enabled": bool(m.get("totp")) or bool(m.get("passkeys")),
        "totp": bool(m.get("totp")),
        "passkeys": [{k: p.get(k) for k in ("id", "name", "rp_id", "created", "last_used")} for p in m.get("passkeys", [])],
        "recovery_codes_left": len(m.get("recovery", {}).get("codes", [])),
        "tokens": [{k: t.get(k) for k in ("id", "name", "created", "last_used")} for t in d.get("tokens", [])],
    }


def _after_change(d: dict) -> list[str] | None:
    """Keep recovery codes in step with the second factors: new codes when 2FA turns on, none when it's off."""
    m = d.setdefault("mfa", {})
    on = bool(m.get("totp")) or bool(m.get("passkeys"))
    if not on:
        m.pop("recovery", None)
        return None
    if not m.get("recovery", {}).get("codes"):
        return _new_recovery_codes(m)
    return None


# ----------------------------------------------------------------------------- TOTP

def _hotp(secret: bytes, counter: int) -> str:
    digest = hmac.new(secret, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** TOTP_DIGITS).zfill(TOTP_DIGITS)


def _b32decode(s: str) -> bytes:
    return base64.b32decode(s + "=" * (-len(s) % 8))


def totp_now(secret_b32: str, at: float | None = None) -> str:
    """The current code (used by tests)."""
    return _hotp(_b32decode(secret_b32), int((at or time.time()) // TOTP_STEP))


def _totp_match(secret_b32: str, code: str, after_counter: int) -> int | None:
    """The time step the code belongs to (±1 step of clock drift), if it's newer than after_counter."""
    secret = _b32decode(secret_b32)
    now = int(time.time() // TOTP_STEP)
    for counter in (now, now - 1, now + 1):
        if counter > after_counter and hmac.compare_digest(_hotp(secret, counter), code):
            return counter
    return None


def begin_totp(username: str) -> dict:
    secret = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    _pending["totp"] = (secret, _now() + 900)
    label = quote(f"{ISSUER}:{username}", safe=":@")  # "Issuer:account", the form authenticator apps expect
    uri = f"otpauth://totp/{label}?secret={secret}&issuer={quote(ISSUER)}&algorithm=SHA1&digits=6&period=30"
    import segno
    # omitsize: a viewBox instead of a fixed width/height, so the page can scale it without cropping the edges.
    # border=4: the standard quiet zone, which scanners need to find the code.
    svg = segno.make(uri, error="m").svg_inline(scale=1, border=4, dark="#000", light="#fff", omitsize=True)
    return {"secret": " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)), "uri": uri, "qr_svg": svg}


def confirm_totp(code: str) -> list[str] | None:
    """Turn on the authenticator app once its first code checks out. Returns new recovery codes, if any were made."""
    secret, expires = _pending.get("totp", (None, 0))
    if not secret or expires < _now():
        raise ValueError("The setup has expired. Start again.")
    counter = _totp_match(secret, _clean(code), -1)
    if counter is None:
        raise PermissionError("That code isn't right. Check the time on your phone, and enter the newest code.")
    out = {}

    def change(d):
        d.setdefault("mfa", {})["totp"] = {"secret": secret, "last_counter": counter, "created": _now()}
        out["codes"] = _after_change(d)
    auth.update(change)
    _pending.pop("totp", None)
    return out["codes"]


def remove_totp():
    auth.update(lambda d: (d.setdefault("mfa", {}).pop("totp", None), _after_change(d)))


# ----------------------------------------------------------------------------- recovery codes

def _clean(code: str) -> str:
    return "".join(c for c in (code or "").upper() if c.isalnum())


def _hash_code(salt: str, code: str) -> str:
    return hashlib.sha256(f"{salt}:{_clean(code)}".encode()).hexdigest()


def _new_recovery_codes(m: dict) -> list[str]:
    salt = secrets.token_hex(16)
    codes = ["".join(secrets.choice(CODE_ALPHABET) for _ in range(12)) for _ in range(RECOVERY_CODES)]
    m["recovery"] = {"salt": salt, "codes": [_hash_code(salt, c) for c in codes], "created": _now()}
    return [f"{c[:4]}-{c[4:8]}-{c[8:]}" for c in codes]


def regenerate_recovery_codes() -> list[str]:
    if not enabled():
        raise ValueError("Turn on two-factor authentication first.")
    out = {}
    auth.update(lambda d: out.setdefault("codes", _new_recovery_codes(d.setdefault("mfa", {}))))
    return out["codes"]


# ----------------------------------------------------------------------------- sign-in check

def verify_code(code: str) -> bool:
    """A 6-digit authenticator code, or a recovery code (used up)."""
    code = _clean(code)
    if not code:
        return False
    with _lock:
        m = _mfa()
        if code.isdigit() and len(code) == TOTP_DIGITS and m.get("totp"):
            t = m["totp"]
            counter = _totp_match(t["secret"], code, int(t.get("last_counter", -1)))
            if counter is None:
                return False
            auth.update(lambda d: d["mfa"]["totp"].__setitem__("last_counter", counter))
            return True
        rec = m.get("recovery") or {}
        h = _hash_code(rec.get("salt", ""), code)
        if any(hmac.compare_digest(h, x) for x in rec.get("codes", [])):
            auth.update(lambda d: d["mfa"]["recovery"]["codes"].remove(h))
            return True
    return False


# ----------------------------------------------------------------------------- passkeys (WebAuthn)

def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _new_challenge(purpose: str) -> bytes:
    now = time.time()
    for c, (_, exp) in list(_challenges.items()):
        if exp < now:
            _challenges.pop(c, None)
    challenge = secrets.token_bytes(32)
    _challenges[challenge] = (purpose, now + CHALLENGE_SECONDS)
    return challenge


def _take_challenge(credential: dict, purpose: str) -> bytes:
    """The challenge the browser signed, if we issued it for this purpose and it's still valid (single use)."""
    try:
        client = json.loads(_unb64u(credential["response"]["clientDataJSON"]))
        challenge = _unb64u(client["challenge"])
    except (KeyError, ValueError, TypeError):
        raise PermissionError("The passkey response is malformed.")
    issued = _challenges.pop(challenge, None)
    if not issued or issued[0] != purpose or issued[1] < time.time():
        raise PermissionError("The passkey request expired. Try again.")
    return challenge


def registration_options(rp_id: str, username: str) -> str:
    from webauthn import generate_registration_options, options_to_json
    from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                          ResidentKeyRequirement, UserVerificationRequirement)
    m = _mfa()
    user_id = m.get("user_id") or _b64u(secrets.token_bytes(16))
    if not m.get("user_id"):
        auth.update(lambda d: d.setdefault("mfa", {}).__setitem__("user_id", user_id))
    opts = generate_registration_options(
        rp_id=rp_id, rp_name=ISSUER, user_name=username, user_id=_unb64u(user_id), user_display_name=username,
        challenge=_new_challenge("register"),
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED, user_verification=UserVerificationRequirement.PREFERRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=_unb64u(p["id"]))
                             for p in m.get("passkeys", []) if p.get("rp_id") == rp_id])
    return options_to_json(opts)


def finish_registration(credential: dict, rp_id: str, origin: str, name: str) -> list[str] | None:
    from webauthn import verify_registration_response
    from webauthn.helpers.exceptions import InvalidRegistrationResponse
    challenge = _take_challenge(credential, "register")
    try:
        v = verify_registration_response(credential=credential, expected_challenge=challenge,
                                         expected_rp_id=rp_id, expected_origin=origin)
    except InvalidRegistrationResponse as e:
        raise PermissionError(f"The passkey couldn't be verified: {e}")
    entry = {"id": _b64u(v.credential_id), "public_key": _b64u(v.credential_public_key),
             "sign_count": v.sign_count, "rp_id": rp_id, "name": (name or "Passkey").strip()[:60] or "Passkey",
             "created": _now(), "last_used": None}
    out = {}

    def change(d):
        keys = d.setdefault("mfa", {}).setdefault("passkeys", [])
        keys[:] = [k for k in keys if k["id"] != entry["id"]] + [entry]
        out["codes"] = _after_change(d)
    auth.update(change)
    return out["codes"]


def authentication_options(rp_id: str) -> str | None:
    """Options for navigator.credentials.get(), or None if no passkey was registered for this host name."""
    from webauthn import generate_authentication_options, options_to_json
    from webauthn.helpers.structs import PublicKeyCredentialDescriptor, UserVerificationRequirement
    keys = [p for p in _mfa().get("passkeys", []) if p.get("rp_id") == rp_id]
    if not keys:
        return None
    return options_to_json(generate_authentication_options(
        rp_id=rp_id, challenge=_new_challenge("login"),
        allow_credentials=[PublicKeyCredentialDescriptor(id=_unb64u(p["id"])) for p in keys],
        user_verification=UserVerificationRequirement.PREFERRED))


def verify_passkey(credential: dict, rp_id: str, origin: str) -> bool:
    from webauthn import verify_authentication_response
    from webauthn.helpers.exceptions import InvalidAuthenticationResponse
    try:
        challenge = _take_challenge(credential, "login")
    except PermissionError:
        return False
    key = next((p for p in _mfa().get("passkeys", []) if p["id"] == credential.get("id")), None)
    if not key or key.get("rp_id") != rp_id:
        return False
    try:
        v = verify_authentication_response(
            credential=credential, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=origin,
            credential_public_key=_unb64u(key["public_key"]), credential_current_sign_count=key.get("sign_count", 0))
    except InvalidAuthenticationResponse:
        return False

    def change(d):
        for p in d["mfa"]["passkeys"]:
            if p["id"] == key["id"]:
                p.update(sign_count=v.new_sign_count, last_used=_now())
    auth.update(change)
    return True


def remove_passkey(passkey_id: str):
    def change(d):
        keys = d.setdefault("mfa", {}).get("passkeys", [])
        if not any(k["id"] == passkey_id for k in keys):
            raise KeyError("No such passkey")
        d["mfa"]["passkeys"] = [k for k in keys if k["id"] != passkey_id]
        _after_change(d)
    auth.update(change)


def disable_all():
    """Command line (lost phone and recovery codes): turn 2FA off, keeping API tokens."""
    auth.update(lambda d: d.pop("mfa", None))


# ----------------------------------------------------------------------------- API tokens

def _token_hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def create_token(name: str) -> str:
    """Returns the token (shown once). It also gets a wrapping of the library key, so it can unlock after a restart."""
    token_id = secrets.token_hex(4)
    secret = _b64u(secrets.token_bytes(32))
    entry = {"id": token_id, "name": (name or "Script").strip()[:60] or "Script", "hash": _token_hash(secret),
             "created": _now(), "last_used": None}
    if vault.exists():
        vault.add_token(token_id, secret)
    auth.update(lambda d: d.setdefault("tokens", []).append(entry))
    return f"{TOKEN_PREFIX}{token_id}_{secret}"


def _parse_token(token: str) -> tuple[str, str] | None:
    if not token.startswith(TOKEN_PREFIX) or token.count("_") < 2:
        return None
    token_id, _, secret = token[len(TOKEN_PREFIX):].partition("_")
    return (token_id, secret) if token_id and secret else None


def check_token(token: str) -> dict | None:
    parsed = _parse_token(token.strip())
    if not parsed:
        return None
    token_id, secret = parsed
    entry = next((t for t in auth.data().get("tokens", []) if t["id"] == token_id), None)
    if not entry or not hmac.compare_digest(entry["hash"], _token_hash(secret)):
        return None
    now = time.time()
    if now - _token_seen.get(token_id, 0) > 3600:
        _token_seen[token_id] = now

        def change(d):
            for t in d.get("tokens", []):
                if t["id"] == token_id:
                    t["last_used"] = int(now)
        try:
            auth.update(change)
        except RuntimeError:
            pass
    return entry


def unlock_with_token(token: str) -> bool:
    parsed = _parse_token(token.strip())
    return bool(parsed) and vault.unlock_with_token(*parsed)


def revoke_token(token_id: str):
    def change(d):
        tokens = d.get("tokens", [])
        if not any(t["id"] == token_id for t in tokens):
            raise KeyError("No such token")
        d["tokens"] = [t for t in tokens if t["id"] != token_id]
    auth.update(change)
    if vault.exists():
        vault.remove_token(token_id)
