"""Watch the inbox folder (e.g. a ScanSnap Home "save to" folder), and any extra watch folders ("shares", each
with a name and tags for what's saved there), and import new PDFs/images automatically.

Polling rather than filesystem events: it is simple, works for network/cloud folders, and lets us wait until
the scanner has finished writing a multi-page file (size + mtime unchanged for STABLE_SECONDS).
Imported files are removed from the inbox once their contents are stored (encrypted) in the library; files that fail
to import go to <inbox>/Failed/. If the server stops in between, the file is still in the inbox and is simply
imported again (recognized as the same document).
"""
import json
import logging
import os
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import analyze, config, db, processor, vault

log = logging.getLogger(__name__)

DEFAULT_DIR = Path(config.DEFAULT_WATCH_DIR).expanduser()
POLL_SECONDS = 3
STABLE_SECONDS = 4
FAILED_DIR = "Failed"
AS_IS_DIR = "Import as-is"   # files dropped here keep their names and skip analysis/AI

# Folders never scanned or removed: hidden/system folders, Synology metadata (@eaDir) and recycle bins (#recycle)
SYSTEM_DIR_PREFIXES = (".", "@", "#")
SYSTEM_DIRS = {"$RECYCLE.BIN", "System Volume Information", "lost+found"}
# Leftovers that don't stop a folder from counting as empty (OS / NAS metadata)
JUNK_FILES = {".DS_Store", "Thumbs.db", "desktop.ini", ".localized"}
JUNK_DIRS = {"@eaDir"}
# Empty folders are removed only after they have been unchanged this long, so a scanner that has just
# created a folder (and is about to write into it) isn't disturbed.
EMPTY_DIR_GRACE = float(os.environ.get("DM_EMPTY_DIR_GRACE", "60"))


def _is_system_dir(name: str) -> bool:
    return name.startswith(SYSTEM_DIR_PREFIXES) or name in SYSTEM_DIRS

_status = {"running": False, "imported": 0, "duplicates": 0, "last_import": None, "last_error": None}
_folder_status: dict[str, dict] = {}  # extra folder name -> counts like _status
_seen: dict[str, tuple[tuple[int, float], float]] = {}  # path -> ((size, mtime), first time seen with that signature)
_wake = threading.Event()
MAX_FOLDERS = 20


def settings() -> tuple[bool, Path]:
    enabled = db.get_setting("watch_enabled", "1") == "1"
    folder = Path(db.get_setting("watch_dir", str(DEFAULT_DIR))).expanduser()
    return enabled, folder


def extra_folders() -> list[dict]:
    """Extra watch folders: [{name, path, tags, enabled}]."""
    try:
        return json.loads(db.get_setting("watch_folders") or "[]")
    except ValueError:
        return []


def _active() -> list[tuple[Path, str | None, str | None, dict]]:
    """(folder, name, tags, status dict) for every folder being watched; name None = the inbox."""
    enabled, inbox = settings()
    out = [(inbox, None, None, _status)] if enabled else []
    for f in extra_folders():
        if f.get("enabled", True):
            st = _folder_status.setdefault(f["name"], {"imported": 0, "duplicates": 0, "last_import": None, "last_error": None})
            out.append((Path(f["path"]), f["name"], f.get("tags") or None, st))
    return out


def _waiting(folder: Path) -> int:
    try:
        return sum(1 for _ in _candidates(folder)) if folder.is_dir() else 0
    except OSError:
        return 0


def status() -> dict:
    enabled, folder = settings()
    pending = _waiting(folder) if enabled else 0
    folders = []
    for f in extra_folders():
        path = Path(f["path"])
        on = f.get("enabled", True)
        st = _folder_status.get(f["name"], {"imported": 0, "duplicates": 0, "last_import": None, "last_error": None})
        folders.append(st | f | {"enabled": on, "exists": path.is_dir(), "waiting": _waiting(path) if on else 0})
    try:
        suggestions = sorted(str(p) for p in config.SHARES_DIR.iterdir() if p.is_dir() and not _is_system_dir(p.name))
    except OSError:
        suggestions = []
    return _status | {"enabled": enabled, "folder": str(folder), "exists": folder.is_dir(), "waiting": pending,
                      "folders": folders, "suggestions": suggestions, "shares_dir": str(config.SHARES_DIR)}


def _check_path(folder: Path, what: str):
    if not folder.is_absolute():
        raise ValueError(f"{what} must be an absolute path (e.g. /inbox)")
    data = config.DATA_DIR.resolve()
    f = folder.resolve()
    if f == data or data in f.parents or f in data.parents:
        raise ValueError(f"{what} can't be inside (or contain) the library's data folder")


def _overlap(a: Path, b: Path) -> bool:
    a, b = a.resolve(), b.resolve()
    return a == b or a in b.parents or b in a.parents


def validate_folder(path: str, others: list[dict] | None = None) -> Path:
    """The scanner inbox (created if missing). others: the extra watch folders it must not overlap."""
    folder = Path(path).expanduser()
    _check_path(folder, "Watch folder")
    for f in extra_folders() if others is None else others:
        if _overlap(folder, Path(f["path"])):
            raise ValueError(f"The inbox can't be (or be inside, or contain) the watch folder \u201c{f['name']}\u201d")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def validate_folders(items: list[dict], inbox: Path | None = None) -> list[dict]:
    """Check and tidy the extra watch folders from Settings. They must already exist: in Docker a folder that
    isn't mounted would otherwise be created inside the container, and files saved there would be lost."""
    if len(items) > MAX_FOLDERS:
        raise ValueError(f"At most {MAX_FOLDERS} watch folders")
    inbox = inbox or settings()[1]
    out: list[dict] = []
    for it in items:
        name = " ".join(str(it.get("name") or "").split())
        path = str(it.get("path") or "").strip()
        if not name and not path:
            continue
        if not name or len(name) > 40:
            raise ValueError("Each watch folder needs a name of up to 40 characters")
        if any(o["name"].lower() == name.lower() for o in out):
            raise ValueError(f"Two watch folders are named \u201c{name}\u201d")
        folder = Path(path).expanduser()
        _check_path(folder, f"The folder of \u201c{name}\u201d")
        if not folder.is_dir():
            raise ValueError(f"{folder} doesn't exist. In Docker, mount the NAS share there first "
                             f"(e.g. /volume1/{name}:{config.SHARES_DIR / name} in the compose file) and restart.")
        if _overlap(folder, inbox):
            raise ValueError(f"\u201c{name}\u201d can't be (or be inside, or contain) the scanner inbox")
        for o in out:
            if _overlap(folder, Path(o["path"])):
                raise ValueError(f"\u201c{name}\u201d and \u201c{o['name']}\u201d overlap")
        out.append({"name": name, "path": str(folder), "tags": analyze.join_tags(str(it.get("tags") or "")),
                    "enabled": bool(it.get("enabled", True))})
    return out


def wake():
    _wake.set()


def start():
    t = threading.Thread(target=_loop, name="dm-watcher", daemon=True)
    t.start()


def settings_before_db() -> tuple[bool, Path]:
    """Watch settings before the database is ready (startup checks): env/default folder."""
    if vault.exists() and not vault.unlocked() or config.AUTH_MODE != "off" and not vault.exists():
        return True, DEFAULT_DIR  # locked (or about to be encrypted): don't open the database yet
    try:
        return settings()
    except Exception:
        return True, DEFAULT_DIR


def _loop():
    _status["running"] = True
    while True:
        try:
            folders = _active()
        except Exception:
            log.exception("Watch folders: couldn't read the settings")
            folders = []
        for folder, name, tags, stats in folders:
            try:
                _scan(folder, name, tags, stats)
            except Exception as e:
                msg = str(e)
                if msg != stats["last_error"]:  # log each distinct problem once, not every few seconds
                    what = f"the watch folder \u201c{name}\u201d" if name else "the scanner inbox"
                    detail = config.write_problem(folder, what) if isinstance(e, PermissionError) else None
                    log.error("Scanning %s failed: %s%s", what, msg, ("\n" + detail) if detail else "")
                stats["last_error"] = msg
        _wake.wait(POLL_SECONDS)
        _wake.clear()


def _candidates(folder: Path):
    allowed = config.PDF_EXTS | config.IMAGE_EXTS
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not _is_system_dir(d) and d != FAILED_DIR]
        for name in files:
            if name.startswith((".", "~")) or Path(name).suffix.lower() not in allowed:
                continue
            yield Path(root) / name


def _scan(folder: Path, name: str | None = None, tags: str | None = None, stats: dict | None = None):
    stats = _status if stats is None else stats
    if name is None:
        folder.mkdir(parents=True, exist_ok=True)
    elif not folder.is_dir():  # an extra folder is never created: it's a mounted share that isn't there
        raise FileNotFoundError(f"{folder} isn't there (is the share mounted?)")
    (folder / AS_IS_DIR).mkdir(exist_ok=True)
    now = time.time()
    present = set()
    for path in _candidates(folder):
        key = str(path)
        present.add(key)
        try:
            st = path.stat()
        except FileNotFoundError:
            continue
        sig = (st.st_size, st.st_mtime)
        prev = _seen.get(key)
        if prev is None or prev[0] != sig:
            _seen[key] = (sig, now)          # new or still being written
            continue
        if st.st_size == 0 or now - prev[1] < STABLE_SECONDS or now - st.st_mtime < STABLE_SECONDS:
            continue
        _import(path, folder, name, tags, stats)
        _seen.pop(key, None)
    for key in list(_seen):
        if key not in present and Path(key).is_relative_to(folder):
            del _seen[key]
    _prune_empty_dirs(folder)


def _is_junk(entry: Path) -> bool:
    name = entry.name
    if entry.is_dir():
        return name in JUNK_DIRS
    return name in JUNK_FILES or name.startswith("._")  # ._* = macOS AppleDouble files on SMB shares


def _prune_empty_dirs(folder: Path):
    """Remove subfolders left empty after their files were imported (the inbox itself, its 'Import as-is'
    and 'Failed' folders, and system folders are kept). Unknown files are never deleted: a folder that
    still holds anything other than OS/NAS metadata stays."""
    keep = {folder, folder / AS_IS_DIR, folder / FAILED_DIR}
    now = time.time()
    for root, dirs, _files in os.walk(folder, topdown=False):
        path = Path(root)
        if path in keep:
            continue
        rel = path.relative_to(folder).parts
        if any(_is_system_dir(part) or part == FAILED_DIR for part in rel):
            continue
        try:
            entries = list(path.iterdir())
            if any(not _is_junk(e) for e in entries):
                continue
            if now - path.stat().st_mtime < EMPTY_DIR_GRACE:
                continue
            for e in entries:
                shutil.rmtree(e) if e.is_dir() else e.unlink()
            path.rmdir()
            log.info("Watch folder: removed empty folder %s", path.relative_to(folder))
        except FileNotFoundError:
            continue
        except OSError as e:
            log.debug("Watch folder: could not remove %s: %s", path, e)


def _import(path: Path, folder: Path, name: str | None = None, tags: str | None = None, stats: dict | None = None):
    """Store the file in the library (processor.ingest reads it, writes it encrypted, then deletes it here).
    Plaintext copies are never made in the library folder."""
    stats = _status if stats is None else stats
    where = f" ({name})" if name else ""
    try:
        mode = "asis" if AS_IS_DIR in path.relative_to(folder).parts else None
        doc, dup = processor.ingest(path, path.name, mode, folder_name=name, folder_tags=tags)
        stats["duplicates" if dup else "imported"] += 1
        stats["last_import"] = {"file": path.name, "id": doc["id"], "duplicate": dup,
                             "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        stats["last_error"] = None
        log.info("Watch folder%s: imported %s -> #%s%s%s", where, vault.shown(path.name), doc["id"],
                 " (duplicate)" if dup else "", " as-is" if mode else "")
    except Exception as e:
        failed = folder / FAILED_DIR
        dest = failed / path.name
        try:
            failed.mkdir(exist_ok=True)
            if dest.exists():
                dest = failed / f"{path.stem}_{uuid.uuid4().hex[:6]}{path.suffix}"
            if path.exists():
                shutil.move(path, dest)
        except OSError:
            log.exception("Watch folder%s: couldn't move %s to %s", where, vault.shown(path.name), failed)
        stats["last_error"] = f"{path.name}: {e}"
        log.exception("Watch folder%s: failed to import %s (moved to %s)", where, vault.shown(path.name), FAILED_DIR)
