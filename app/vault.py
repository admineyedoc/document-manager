"""Encryption at rest for the whole library: database, document files, thumbnails, trash, backups and scan pages.

Keys
* One random 256-bit **master key** protects everything. It never touches the disk unencrypted.
* `vault.json` (in the data folder) holds the master key wrapped (AES-256-GCM) by a key derived from the admin
  password with Argon2id (64 MiB, 3 passes). After a restart the library stays locked until someone signs in.
* The **recovery key** is the master key itself, written in base32 with a checksum. It opens the library when the
  password is lost (`python -m app.auth reset`) or when vault.json is lost or damaged.
* Separate keys for each use are derived from the master key with HKDF-SHA256: the database key, the file key,
  the file-name key and a key-check value.

What is encrypted, and how
* Database (documents, full-text index, settings, AI usage) and its snapshots: SQLCipher 4. Every 4 KiB page is
  encrypted with AES-256-CBC and authenticated with HMAC-SHA512, including the WAL journal.
* Files (documents, trash, thumbnails, camera-scan pages): AES-256-GCM in 64 KiB chunks (the STREAM construction:
  chunk counter and last-chunk flag in the nonce), with a fresh random 128-bit salt and per-file key for every
  write. Any change, truncation, reordering or swap of chunks is detected.
* File names: documents are stored as `files/<hex>` where <hex> is a keyed HMAC of the logical path, so names
  ("2024-03-14_Bank_Statement_4821.pdf"), years and types are not visible on disk.

Not covered: the scanner inbox (the scanner writes plaintext there; files leave it as soon as they're imported),
and data in memory while the server runs. auth.json holds only a password hash; session.key only signs cookies.
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import struct
import threading
import time
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import config

log = logging.getLogger("document-manager.vault")

VAULT_FILE = config.DATA_DIR / "vault.json"
FORMAT = 1
ARGON2 = {"iterations": 3, "lanes": 4, "memory_cost": 64 * 1024}  # KiB; RFC 9106's second recommended option

MAGIC = b"DMENC01\n"           # encrypted-file header: magic (8) + salt (16)
SALT_LEN = 16
HEADER_LEN = len(MAGIC) + SALT_LEN
CHUNK = 64 * 1024              # plaintext bytes per chunk
TAG = 16
SQLITE_MAGIC = b"SQLite format 3\x00"
MAPPED_DIRS = ("files", "incoming", "trash")   # top folders whose file names are hidden

_lock = threading.RLock()
_master: bytes | None = None
_keys: dict[str, bytes] = {}


class Locked(RuntimeError):
    """The library is encrypted and hasn't been unlocked with the password yet."""


class NeedRecovery(Exception):
    """The password is right but doesn't open the library (vault.json missing, or the password was changed
    outside the app, e.g. in DM_PASSWORD): the recovery key is needed once."""


class BadRecoveryKey(ValueError):
    pass


class DecryptError(ValueError):
    pass


# ----------------------------------------------------------------------------- state

def exists() -> bool:
    return VAULT_FILE.exists()


def unlocked() -> bool:
    return _master is not None


def active() -> bool:
    """True when reads/writes go through encryption (the library is encrypted and unlocked)."""
    return _master is not None


def _read() -> dict:
    try:
        data = json.loads(VAULT_FILE.read_text())
    except (OSError, ValueError) as e:
        raise RuntimeError(f"{VAULT_FILE} is unreadable ({e})") from e
    if data.get("format") != FORMAT:
        raise RuntimeError(f"{VAULT_FILE}: unsupported format {data.get('format')!r}")
    return data


def _write(data: dict):
    tmp = VAULT_FILE.with_name(f".{VAULT_FILE.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, VAULT_FILE)


def state() -> str | None:
    """None (no vault), 'migrating' (existing data still being encrypted) or 'encrypted'."""
    return _read().get("state") if exists() else None


def set_state(value: str):
    with _lock:
        data = _read()
        data["state"] = value
        _write(data)


def recovery_key_saved() -> bool:
    return bool(_read().get("recovery_key_saved")) if exists() else True


def mark_recovery_key_saved():
    with _lock:
        data = _read()
        data["recovery_key_saved"] = True
        _write(data)


def status() -> dict:
    if not exists():
        return {"enabled": False}
    data = _read()
    return {"enabled": True, "unlocked": unlocked(), "state": data.get("state"),
            "recovery_key_saved": bool(data.get("recovery_key_saved")),
            "database": "SQLCipher 4 (AES-256-CBC + HMAC-SHA512 per page)",
            "files": "AES-256-GCM, 64 KiB authenticated chunks, per-file keys",
            "key": "256-bit master key, wrapped with Argon2id(password)"}


# ----------------------------------------------------------------------------- keys

def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _unb64(s: str) -> bytes:
    return base64.b64decode(s)


def _hkdf(master: bytes, info: bytes, salt: bytes | None = None) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(master)


def _check_value(master: bytes) -> str:
    return _b64(_hkdf(master, b"dm-key-check-v1")[:16])


def _kek(password: str, params: dict) -> bytes:
    return Argon2id(salt=_unb64(params["salt"]), length=32, iterations=params["iterations"],
                    lanes=params["lanes"], memory_cost=params["memory_cost"]).derive(password.encode())


def _wrap(master: bytes, password: str) -> dict:
    params = {"kdf": "argon2id", "salt": _b64(secrets.token_bytes(16)), **ARGON2}
    nonce = secrets.token_bytes(12)
    ct = AESGCM(_kek(password, params)).encrypt(nonce, master, b"dm-vault-v1")
    return params | {"wrapped": _b64(nonce + ct), "created": int(time.time())}


def _unwrap(entry: dict, password: str) -> bytes | None:
    blob = _unb64(entry["wrapped"])
    try:
        return AESGCM(_kek(password, entry)).decrypt(blob[:12], blob[12:], b"dm-vault-v1")
    except InvalidTag:
        return None


def _set_master(master: bytes):
    global _master
    _keys.clear()
    _keys.update(db=_hkdf(master, b"dm-database-v1"), files=_hkdf(master, b"dm-files-v1"),
                 names=_hkdf(master, b"dm-names-v1"))
    _master = master


def lock():
    """Forget the keys (used by tests and the command-line tools)."""
    global _master
    _master = None
    _keys.clear()


def create(password: str) -> str:
    """Make a new master key for this library, wrapped with `password`. The library starts in state
    'migrating' so existing (unencrypted) data is encrypted by migrate.run() before use. Returns the recovery key."""
    with _lock:
        if exists():
            raise RuntimeError("This library already has an encryption key")
        if library_looks_encrypted():
            raise NeedRecovery("The library is encrypted but its key file (vault.json) is missing.")
        master = secrets.token_bytes(32)
        _write({"format": FORMAT, "state": "migrating", "recovery_key_saved": False,
                "check": _check_value(master), "passwords": [_wrap(master, password)],
                "created": int(time.time())})
        _set_master(master)
        log.info("Created the library's encryption key.")
        return recovery_key()


def unlock(password: str) -> bool:
    """Unlock with the admin password. False if it doesn't open this library (see NeedRecovery)."""
    with _lock:
        if unlocked():
            return True
        data = _read()
        for entry in data.get("passwords", []):
            master = _unwrap(entry, password)
            if master is not None and hmac.compare_digest(_check_value(master), data["check"]):
                _set_master(master)
                log.info("Library unlocked.")
                return True
        return False


def set_password(password: str):
    """Wrap the (unlocked) master key with a new password. The old wrapping is removed only after the new one is
    safely written, so an interruption never leaves the library without a working password."""
    with _lock:
        if not unlocked():
            raise Locked("Unlock the library first")
        data = _read()
        new = _wrap(_master, password)
        data["passwords"] = data.get("passwords", []) + [new]
        _write(data)
        data["passwords"] = [new]
        _write(data)


def _token_kek(secret: str) -> bytes:
    return _hkdf(secret.encode(), b"dm-token-kek-v1")  # API tokens are 256-bit random: no slow KDF needed


def add_token(token_id: str, secret: str):
    """Let an API token unlock the library (its own wrapping of the master key)."""
    with _lock:
        if not unlocked():
            raise Locked("Unlock the library first")
        data = _read()
        nonce = secrets.token_bytes(12)
        wrapped = AESGCM(_token_kek(secret)).encrypt(nonce, _master, b"dm-vault-token-v1")
        data.setdefault("tokens", {})[token_id] = _b64(nonce + wrapped)
        _write(data)


def remove_token(token_id: str | None = None):
    """Remove one token's wrapping (or all of them, with None)."""
    with _lock:
        data = _read()
        if token_id is None:
            data.pop("tokens", None)
        else:
            data.get("tokens", {}).pop(token_id, None)
        _write(data)


def unlock_with_token(token_id: str, secret: str) -> bool:
    with _lock:
        if unlocked():
            return True
        if not exists():
            return False
        data = _read()
        blob = data.get("tokens", {}).get(token_id)
        if not blob:
            return False
        raw = _unb64(blob)
        try:
            master = AESGCM(_token_kek(secret)).decrypt(raw[:12], raw[12:], b"dm-vault-token-v1")
        except InvalidTag:
            return False
        if not hmac.compare_digest(_check_value(master), data["check"]):
            return False
        _set_master(master)
        log.info("Library unlocked with an API token.")
        return True


def recover(key_text: str, password: str):
    """Unlock with the recovery key and make `password` the one that opens the library from now on.
    Also rebuilds a missing vault.json."""
    master = parse_recovery_key(key_text)
    with _lock:
        if exists():
            data = _read()
            if not hmac.compare_digest(_check_value(master), data["check"]):
                raise BadRecoveryKey("That recovery key doesn't belong to this library.")
            _set_master(master)
            set_password(password)
        else:
            if not _db_opens_with(master):
                raise BadRecoveryKey("That recovery key doesn't open this library's database.")
            _write({"format": FORMAT, "state": "migrating", "recovery_key_saved": True,
                    "check": _check_value(master), "passwords": [_wrap(master, password)],
                    "created": int(time.time())})
            _set_master(master)
    log.info("Library unlocked with the recovery key; the password now opens it.")


def library_looks_encrypted() -> bool:
    db = config.DB_PATH
    try:
        with open(db, "rb") as f:
            head = f.read(16)
    except FileNotFoundError:
        return False
    return len(head) == 16 and head != SQLITE_MAGIC


def _db_opens_with(master: bytes) -> bool:
    import sqlcipher3.dbapi2 as sqlite
    if not config.DB_PATH.exists():
        return True  # nothing to check against (no database yet)
    con = sqlite.connect(f"file:{config.DB_PATH}?mode=ro", uri=True)
    try:
        con.execute(f"PRAGMA key = \"x'{_hkdf(master, b'dm-database-v1').hex()}'\"")
        con.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return True
    except sqlite.DatabaseError:
        return False
    finally:
        con.close()


# Recovery key: base32 of the master key + a 3-byte checksum = 56 characters, in 14 groups of 4 (ABCD-EFGH-...).
def recovery_key() -> str:
    if not unlocked():
        raise Locked("Unlock the library first")
    raw = base64.b32encode(_master + hashlib.sha256(_master).digest()[:3]).decode()
    return "-".join(raw[i:i + 4] for i in range(0, len(raw), 4))


def parse_recovery_key(text: str) -> bytes:
    s = "".join(c for c in (text or "").upper() if c.isalnum()).translate(str.maketrans("018", "OIB"))
    try:
        raw = base64.b32decode(s + "=" * (-len(s) % 8))
    except ValueError:
        raw = b""
    if len(raw) != 35 or hashlib.sha256(raw[:32]).digest()[:3] != raw[32:]:
        raise BadRecoveryKey("That isn't a valid recovery key. Check it for typos.")
    return raw[:32]


def db_key_hex() -> str:
    """SQLCipher raw key (no extra PBKDF2: the key is already random)."""
    if not unlocked():
        raise Locked("The library is locked")
    return _keys["db"].hex()


# ----------------------------------------------------------------------------- command-line unlock

def unlock_for_cli():
    """Command-line tools (backup, export) run in their own process, so they unlock the library themselves:
    DM_PASSWORD or DM_RECOVERY_KEY from the environment, otherwise a password prompt."""
    if unlocked() or not exists() and not library_looks_encrypted():
        return
    if os.environ.get("DM_RECOVERY_KEY"):
        try:
            master = parse_recovery_key(os.environ["DM_RECOVERY_KEY"])
        except BadRecoveryKey as e:
            raise SystemExit(str(e))
        ok = hmac.compare_digest(_check_value(master), _read()["check"]) if exists() else _db_opens_with(master)
        if not ok:
            raise SystemExit("DM_RECOVERY_KEY doesn't belong to this library.")
        _set_master(master)
        return
    if not exists():
        raise SystemExit("The library's key file (vault.json) is missing. Set DM_RECOVERY_KEY to your recovery key.")
    password = os.environ.get("DM_PASSWORD")
    if not password:
        import getpass
        import sys
        if not sys.stdin.isatty():
            raise SystemExit("The library is encrypted. Run this with -it so it can ask for the password, "
                             "or set DM_PASSWORD (or DM_RECOVERY_KEY) for this command.")
        password = getpass.getpass("Library password: ")
    if not unlock(password):
        raise SystemExit("That password doesn't unlock the library.")


# ----------------------------------------------------------------------------- file names

def disk_path(rel: str | Path) -> Path:
    """Where the file for a logical library path (e.g. 'files/2024/Invoice.pdf') is stored. When the library is
    encrypted, names under files/, incoming/ and trash/ are replaced by a keyed hash so they reveal nothing."""
    rel = Path(rel)
    if not active() or rel.parts[0] not in MAPPED_DIRS:
        return config.DATA_DIR / rel
    digest = hmac.new(_keys["names"], rel.as_posix().encode(), hashlib.sha256).hexdigest()[:40]
    return config.DATA_DIR / rel.parts[0] / digest


def shown(name) -> str:
    """A file name for the log: hidden when the library is encrypted (container logs aren't encrypted)."""
    return "[name hidden]" if active() else str(name)


# ----------------------------------------------------------------------------- file contents

def _file_key(salt: bytes) -> AESGCM:
    return AESGCM(_hkdf(_keys["files"], b"dm-file-v1", salt))


def _nonce(i: int, last: bool) -> bytes:
    return struct.pack(">Q", i).rjust(11, b"\0") + (b"\x01" if last else b"\x00")


def encrypt(data: bytes) -> bytes:
    salt = secrets.token_bytes(SALT_LEN)
    header = MAGIC + salt
    aes = _file_key(salt)
    out = [header]
    n = max(1, -(-len(data) // CHUNK))
    for i in range(n):
        out.append(aes.encrypt(_nonce(i, i == n - 1), data[i * CHUNK:(i + 1) * CHUNK], header))
    return b"".join(out)


def decrypt(blob: bytes) -> bytes:
    if not blob.startswith(MAGIC) or len(blob) < HEADER_LEN + TAG:
        raise DecryptError("not an encrypted library file")
    header = blob[:HEADER_LEN]
    aes = _file_key(blob[len(MAGIC):HEADER_LEN])
    body = memoryview(blob)[HEADER_LEN:]
    step = CHUNK + TAG
    n = max(1, -(-len(body) // step))
    out = []
    try:
        for i in range(n):
            out.append(aes.decrypt(_nonce(i, i == n - 1), bytes(body[i * step:(i + 1) * step]), header))
    except InvalidTag:
        raise DecryptError("the file is damaged or has been tampered with") from None
    return b"".join(out)


def is_encrypted(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(len(MAGIC)) == MAGIC
    except FileNotFoundError:
        return False


def read_bytes(path: Path) -> bytes:
    """A library file's contents (decrypted when the library is encrypted)."""
    blob = Path(path).read_bytes()
    if not active():
        if blob.startswith(MAGIC):
            raise Locked("The library is locked")
        return blob
    try:
        return decrypt(blob)
    except DecryptError as e:
        raise DecryptError(f"Can't decrypt {shown(path)}: {e}") from None


def plain_size(path: Path) -> int:
    size = Path(path).stat().st_size
    if not active():
        return size
    body = size - HEADER_LEN
    return body - TAG * max(1, -(-body // (CHUNK + TAG)))


def write_bytes(path: Path, data: bytes):
    """Write a library file atomically (encrypted when the library is encrypted)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    blob = encrypt(data) if active() else data
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.part")
    try:
        with open(tmp, "wb") as f:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
