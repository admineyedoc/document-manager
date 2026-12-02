"""Library maintenance: database snapshots and a consistency check. Safe to run while the app is running.

    python -m app.backup              # snapshot the database to <data>/backups/, keep the newest 7
    python -m app.backup --keep 14    # keep more snapshots
    python -m app.backup check        # integrity check + files missing from / unknown to the database

In Docker: docker exec document-manager python -m app.backup
"""
import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from . import config

BACKUP_DIR = config.DATA_DIR / "backups"


def snapshot(keep: int) -> Path:
    """Consistent copy of the live database (SQLite online backup; includes the WAL)."""
    if not config.DB_PATH.exists():
        sys.exit(f"No database at {config.DB_PATH}")
    BACKUP_DIR.mkdir(exist_ok=True)
    out = BACKUP_DIR / f"documents-{datetime.now():%Y-%m-%d-%H%M%S}.db"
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
        sys.exit(f"Snapshot failed the integrity check: {ok}")
    tmp.replace(out)
    for old in sorted(BACKUP_DIR.glob("documents-*.db"))[:-keep] if keep > 0 else []:
        old.unlink()
    return out


def check() -> int:
    """Report problems; returns the number found."""
    con = sqlite3.connect(f"file:{config.DB_PATH}?mode=ro", uri=True, timeout=60)
    problems = 0
    ok = con.execute("PRAGMA integrity_check").fetchone()[0]
    print(f"Database integrity: {ok}")
    problems += ok != "ok"
    rows = con.execute("SELECT id, stored_path, status FROM documents").fetchall()
    con.close()
    known = {p for _, p, _ in rows if p}
    missing = [(i, p) for i, p, s in rows if p and s == "done" and not (config.DATA_DIR / p).exists()]
    unknown = [p for p in config.FILES_DIR.rglob("*")
               if p.is_file() and not p.name.startswith(".") and str(p.relative_to(config.DATA_DIR)) not in known]
    print(f"Documents: {len(rows)}")
    if missing:
        print(f"\n{len(missing)} document(s) whose file is missing (restore these files from a backup):")
        for i, p in missing:
            print(f"  #{i}  {p}")
    if unknown:
        print(f"\n{len(unknown)} file(s) in files/ that the database doesn't know "
              "(move them to the inbox's 'Import as-is' folder to add them back):")
        for p in unknown:
            print(f"  {p.relative_to(config.DATA_DIR)}")
    if not missing and not unknown:
        print("Files: all present, none unaccounted for")
    return problems + len(missing) + len(unknown)


def main():
    ap = argparse.ArgumentParser(prog="python -m app.backup", description=__doc__.split("\n\n")[0])
    ap.add_argument("command", nargs="?", default="snapshot", choices=["snapshot", "check"])
    ap.add_argument("--keep", type=int, default=7, help="snapshots to keep (default 7; 0 keeps all)")
    args = ap.parse_args()
    if args.command == "check":
        sys.exit(1 if check() else 0)
    out = snapshot(args.keep)
    print(f"Snapshot: {out} ({out.stat().st_size / 1e6:.1f} MB, integrity ok)")


if __name__ == "__main__":
    main()
