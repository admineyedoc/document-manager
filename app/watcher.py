"""Watch an inbox folder (e.g. a ScanSnap Home "save to" folder) and import new PDFs/images automatically.

Polling rather than filesystem events: it is simple, works for network/cloud folders, and lets us wait until
the scanner has finished writing a multi-page file (size + mtime unchanged for STABLE_SECONDS).
Imported files are moved out of the inbox; files that fail to import go to <inbox>/Failed/.
"""
import logging
import os
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import config, db, processor

log = logging.getLogger(__name__)

DEFAULT_DIR = Path(config.DEFAULT_WATCH_DIR).expanduser()  # ~/Scanner Inbox: outside ~/Documents, so no macOS privacy prompt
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
_seen: dict[str, tuple[tuple[int, float], float]] = {}  # path -> ((size, mtime), first time seen with that signature)
_wake = threading.Event()


def settings() -> tuple[bool, Path]:
    enabled = db.get_setting("watch_enabled", "1") == "1"
    folder = Path(db.get_setting("watch_dir", str(DEFAULT_DIR))).expanduser()
    return enabled, folder


def status() -> dict:
    enabled, folder = settings()
    pending = 0
    if enabled and folder.is_dir():
        pending = sum(1 for _ in _candidates(folder))
    return _status | {"enabled": enabled, "folder": str(folder), "exists": folder.is_dir(), "waiting": pending}


def validate_folder(path: str) -> Path:
    folder = Path(path).expanduser()
    if not folder.is_absolute():
        raise ValueError("Watch folder must be an absolute path (e.g. ~/Scanner Inbox)")
    data = config.DATA_DIR.resolve()
    f = folder.resolve()
    if f == data or data in f.parents or f in data.parents:
        raise ValueError("Watch folder can't be inside (or contain) the library's data folder")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def wake():
    _wake.set()


def start():
    t = threading.Thread(target=_loop, name="dm-watcher", daemon=True)
    t.start()


def settings_before_db() -> tuple[bool, Path]:
    """Watch settings before the database is ready (startup checks): env/default folder."""
    try:
        return settings()
    except Exception:
        return True, DEFAULT_DIR


def _loop():
    _status["running"] = True
    while True:
        try:
            _scan()
        except Exception as e:
            msg = str(e)
            if msg != _status["last_error"]:  # log each distinct problem once, not every few seconds
                _, folder = settings()
                detail = config.write_problem(folder, "the scanner inbox") if isinstance(e, PermissionError) else None
                log.error("Watch folder scan failed: %s%s", msg, ("\n" + detail) if detail else "")
            _status["last_error"] = msg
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


def _scan():
    enabled, folder = settings()
    if not enabled:
        return
    folder.mkdir(parents=True, exist_ok=True)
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
        _import(path, folder)
        _seen.pop(key, None)
    for key in list(_seen):
        if key not in present:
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


def _import(path: Path, folder: Path):
    # Take it out of the inbox first (atomic on the same volume). The staging folder keeps the file's path
    # inside the inbox, so if the server stops before it is recorded, processor.recover() can put it back.
    staging = config.INCOMING_DIR / f"watch-{uuid.uuid4().hex}"
    tmp = staging / path.relative_to(folder)
    try:
        tmp.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(path, tmp)
    except OSError as e:
        _remove_empty_tree(staging)
        log.info("Watch folder: %s not ready yet (%s)", path.name, e)
        return
    try:
        mode = "asis" if AS_IS_DIR in path.relative_to(folder).parts else None
        doc, dup = processor.ingest(tmp, path.name, mode)
        _status["duplicates" if dup else "imported"] += 1
        _status["last_import"] = {"file": path.name, "id": doc["id"], "duplicate": dup,
                                  "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        _status["last_error"] = None
        log.info("Watch folder: imported %s -> #%s%s%s", path.name, doc["id"], " (duplicate)" if dup else "",
                 " as-is" if mode else "")
    except Exception as e:
        failed = folder / FAILED_DIR
        failed.mkdir(exist_ok=True)
        dest = failed / path.name
        if dest.exists():
            dest = failed / f"{path.stem}_{uuid.uuid4().hex[:6]}{path.suffix}"
        if tmp.exists():
            shutil.move(tmp, dest)
        _status["last_error"] = f"{path.name}: {e}"
        log.exception("Watch folder: failed to import %s (moved to %s)", path.name, dest)
    finally:
        _remove_empty_tree(staging)


def _remove_empty_tree(root: Path):
    """Remove a staging folder and its subfolders if they hold no files (never deletes files)."""
    for d in sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True) + [root]:
        try:
            d.rmdir()
        except OSError:
            pass
