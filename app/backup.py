"""Library maintenance: database snapshots (scheduled daily from the app, or on demand) and a consistency check.
Safe to run while the app is running.

    python -m app.backup              # snapshot the database to <data>/backups/ now
    python -m app.backup --keep 14    # ... keeping the newest 14 (default: the number set in Settings, else 7)
    python -m app.backup check        # integrity check + files missing from / unknown to the database

In Docker: docker exec document-manager python -m app.backup
"""
import argparse
import json
import logging
import os
import re
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config, db

log = logging.getLogger(__name__)

BACKUP_DIR = config.DATA_DIR / "backups"
SNAPSHOT_RE = re.compile(r"documents-\d{4}-\d{2}-\d{2}-\d{6}(_\d+)?\.db")
DEFAULTS = {"backup_enabled": "1", "backup_time": "02:00", "backup_keep": "7",
            "backup_tz": os.environ.get("TZ") or "UTC"}
_lock = threading.Lock()
_wake = threading.Event()


# ----------------------------------------------------------------------------- snapshots

def snapshot(keep: int) -> Path:
    """Consistent copy of the live database (SQLite online backup, includes the WAL), integrity-checked.
    Keeps the newest `keep` snapshots (0 = keep all)."""
    if not config.DB_PATH.exists():
        raise RuntimeError(f"No database at {config.DB_PATH}")
    BACKUP_DIR.mkdir(exist_ok=True)
    base = f"documents-{datetime.now():%Y-%m-%d-%H%M%S}"
    out, n = BACKUP_DIR / f"{base}.db", 2
    while out.exists():
        out, n = BACKUP_DIR / f"{base}_{n}.db", n + 1
    tmp = out.with_suffix(".db.partial")
    src = sqlite3.connect(config.DB_PATH, timeout=60)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
        ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        dst.close()
        src.close()
    if ok != "ok":
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Snapshot failed the integrity check: {ok}")
    tmp.replace(out)
    if keep > 0:
        for old in list_snapshots()[keep:]:
            (BACKUP_DIR / old["name"]).unlink(missing_ok=True)
    return out


def list_snapshots() -> list[dict]:
    """Newest first."""
    if not BACKUP_DIR.is_dir():
        return []
    snaps = [p for p in BACKUP_DIR.iterdir() if SNAPSHOT_RE.fullmatch(p.name)]
    snaps.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [{"name": p.name, "size": p.stat().st_size,
             "created": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")}
            for p in snaps]


def snapshot_path(name: str) -> Path | None:
    p = BACKUP_DIR / name
    return p if SNAPSHOT_RE.fullmatch(name) and p.is_file() else None


def run_now(trigger: str = "manual", keep: int | None = None) -> dict:
    """Take a snapshot and record the outcome (shown in Settings)."""
    with _lock:
        started = datetime.now(timezone.utc)
        result = {"at": started.isoformat(timespec="seconds"), "trigger": trigger}
        try:
            out = snapshot(settings()["keep"] if keep is None else keep)
            result.update(ok=True, file=out.name, size=out.stat().st_size)
            log.info("Backup: snapshot %s (%s)", out.name, trigger)
        except Exception as e:
            result.update(ok=False, error=str(e))
            log.exception("Backup: snapshot failed (%s)", trigger)
        db.set_setting("backup_last", json.dumps(result))
        return result


# ----------------------------------------------------------------------------- consistency check

def check() -> dict:
    con = sqlite3.connect(f"file:{config.DB_PATH}?mode=ro", uri=True, timeout=60)
    try:
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        rows = con.execute("SELECT id, stored_path, status FROM documents").fetchall()
    finally:
        con.close()
    known = {p for _, p, _ in rows if p}
    missing = [{"id": i, "path": p} for i, p, s in rows if p and s == "done" and not (config.DATA_DIR / p).exists()]
    unknown = sorted(str(p.relative_to(config.DATA_DIR)) for p in config.FILES_DIR.rglob("*")
                     if p.is_file() and not p.name.startswith(".")
                     and str(p.relative_to(config.DATA_DIR)) not in known)
    return {"integrity": integrity, "documents": len(rows), "missing": missing, "unknown": unknown,
            "ok": integrity == "ok" and not missing and not unknown}


# ----------------------------------------------------------------------------- schedule

def settings() -> dict:
    g = lambda k: db.get_setting(k, DEFAULTS[k])
    return {"enabled": g("backup_enabled") == "1", "time": g("backup_time"),
            "keep": int(g("backup_keep")), "timezone": g("backup_tz")}


def validate(enabled=None, time_=None, keep=None, tz=None) -> dict:
    """Checked values for db.set_setting; raises ValueError."""
    out = {}
    if enabled is not None:
        out["backup_enabled"] = "1" if enabled else "0"
    if time_ is not None:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", time_):
            raise ValueError("Backup time must be HH:MM")
        out["backup_time"] = time_
    if keep is not None:
        if not 1 <= int(keep) <= 365:
            raise ValueError("Keep between 1 and 365 snapshots")
        out["backup_keep"] = str(int(keep))
    if tz is not None:
        _zone(tz, strict=True)
        out["backup_tz"] = tz
    return out


def save(values: dict):
    """Store values returned by validate() and re-check the schedule."""
    for k, v in values.items():
        db.set_setting(k, v)
    _wake.set()


def _zone(name: str, strict=False):
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        if strict:
            raise ValueError(f"Unknown time zone {name!r}")
        return timezone.utc


def _last() -> dict | None:
    raw = db.get_setting("backup_last")
    return json.loads(raw) if raw else None


def _due_times(s: dict, now: datetime) -> tuple[datetime, datetime]:
    """(most recent scheduled time at or before now, next scheduled time after now), in the schedule's zone."""
    zone = _zone(s["timezone"])
    local = now.astimezone(zone)
    hh, mm = map(int, s["time"].split(":"))
    today = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if today <= local:
        return today, today + timedelta(days=1)
    return today - timedelta(days=1), today


def status() -> dict:
    s = settings()
    last = _last()
    nxt = None
    if s["enabled"]:
        prev, nxt = _due_times(s, datetime.now(timezone.utc))
        if not last or datetime.fromisoformat(last["at"]) < prev:
            nxt = prev  # missed (server was off): runs within a minute
    return {**s, "last": last, "next": nxt.isoformat(timespec="minutes") if nxt else None,
            "snapshots": list_snapshots(), "folder": str(BACKUP_DIR)}


def _tick():
    s = settings()
    if not s["enabled"]:
        return
    prev, _ = _due_times(s, datetime.now(timezone.utc))
    last = _last()
    if not last or datetime.fromisoformat(last["at"]) < prev:  # also catches up after the server was off
        run_now("scheduled")


def start():
    def loop():
        time.sleep(20)  # let startup recovery and the queue settle first
        while True:
            try:
                _tick()
            except Exception:
                log.exception("Backup scheduler error")
            _wake.wait(30)
            _wake.clear()
    threading.Thread(target=loop, name="dm-backup", daemon=True).start()


# ----------------------------------------------------------------------------- CLI

def main():
    ap = argparse.ArgumentParser(prog="python -m app.backup", description=__doc__.split("\n\n")[0])
    ap.add_argument("command", nargs="?", default="snapshot", choices=["snapshot", "check"])
    ap.add_argument("--keep", type=int, help="snapshots to keep (default: the Settings value, else 7; 0 keeps all)")
    args = ap.parse_args()
    if args.command == "check":
        r = check()
        print(f"Database integrity: {r['integrity']}\nDocuments: {r['documents']}")
        if r["missing"]:
            print(f"\n{len(r['missing'])} document(s) whose file is missing (restore these files from a backup):")
            for m in r["missing"]:
                print(f"  #{m['id']}  {m['path']}")
        if r["unknown"]:
            print(f"\n{len(r['unknown'])} file(s) in files/ that the database doesn't know "
                  "(move them to the inbox's 'Import as-is' folder to add them back):")
            for p in r["unknown"]:
                print(f"  {p}")
        if not r["missing"] and not r["unknown"]:
            print("Files: all present, none unaccounted for")
        sys.exit(0 if r["ok"] else 1)
    r = run_now("command line", args.keep)
    if not r["ok"]:
        sys.exit(r["error"])
    print(f"Snapshot: {BACKUP_DIR / r['file']} ({r['size'] / 1e6:.1f} MB, integrity ok)")


if __name__ == "__main__":
    main()
