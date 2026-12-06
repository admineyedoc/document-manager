"""One-time encryption of an existing (unencrypted) library, run right after the encryption key is created.

Every step can be repeated: if the server stops part-way, the next unlock carries on where it left off.
1. The database is copied into a new SQLCipher database (sqlcipher_export), checked, and swapped in.
2. Each document file is encrypted to its hidden name and the readable original removed; thumbnails are
   encrypted in place.
3. Database snapshots in backups/ are encrypted; leftover camera-scan photos are deleted.
"""
import logging
import os
from pathlib import Path

import sqlcipher3.dbapi2 as sqlite

from . import config, db, vault

log = logging.getLogger("document-manager.encrypt")

progress = {"done": 0, "total": 0, "step": ""}


def _is_plain_sqlite(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(16) == vault.SQLITE_MAGIC
    except FileNotFoundError:
        return False


def encrypt_database(path: Path):
    """Replace a plaintext SQLite database with an encrypted copy (no-op if it's already encrypted)."""
    if not _is_plain_sqlite(path):
        return
    key = vault.db_key_hex()
    tmp = path.with_name(path.name + ".encrypting")
    tmp.unlink(missing_ok=True)
    src = sqlite.connect(path)
    try:
        src.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        counts = {t: src.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]
                  for (t,) in src.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                          "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%fts_%'")}
        src.execute(f"ATTACH DATABASE ? AS enc KEY \"x'{key}'\"", (str(tmp),))
        src.execute("SELECT sqlcipher_export('enc')")
        src.execute("DETACH DATABASE enc")
    finally:
        src.close()
    chk = sqlite.connect(tmp)
    try:
        chk.execute(f"PRAGMA key = \"x'{key}'\"")
        ok = chk.execute("PRAGMA integrity_check").fetchone()[0]
        for t, n in counts.items():
            if chk.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] != n:
                ok = f"row count of {t} differs"
        if path == config.DB_PATH:
            chk.execute("PRAGMA journal_mode=WAL")
    finally:
        chk.close()
    if ok != "ok":
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Encrypted copy of {path.name} failed its check: {ok}")
    for suffix in ("-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)  # empty after the checkpoint and close
    os.replace(tmp, path)


def _encrypt_file_in_place(path: Path):
    if path.exists() and not vault.is_encrypted(path):
        vault.write_bytes(path, path.read_bytes())


def run():
    if vault.state() != "migrating":
        return
    log.info("Encrypting the library. This runs once and can take a few minutes for a large library.")
    progress.update(step="database", done=0, total=0)
    db.close()
    encrypt_database(config.DB_PATH)
    db.init()

    with db.tx() as c:
        rows = [dict(r) for r in c.execute("SELECT id, stored_path FROM documents")]
    progress.update(step="documents", done=0, total=len(rows))
    for i, r in enumerate(rows, 1):
        if r["stored_path"]:
            src = config.DATA_DIR / r["stored_path"]
            dst = vault.disk_path(r["stored_path"])
            if src != dst and src.is_file():
                if not (dst.exists() and vault.is_encrypted(dst)):
                    vault.write_bytes(dst, src.read_bytes())
                src.unlink()
        _encrypt_file_in_place(config.THUMBS_DIR / f"{r['id']}.png")
        progress["done"] = i
        if i % 50 == 0:
            log.info("Encrypting: %d of %d documents", i, len(rows))

    for folder in (config.FILES_DIR, config.TRASH_DIR, config.INCOMING_DIR):  # now-empty year folders etc.
        for d in sorted((d for d in folder.rglob("*") if d.is_dir()), key=lambda d: len(d.parts), reverse=True):
            try:
                d.rmdir()
            except OSError:
                pass

    progress.update(step="backups", done=0, total=0)
    backups = config.DATA_DIR / "backups"
    if backups.is_dir():
        for p in sorted(backups.glob("*.db")):
            encrypt_database(p)
    scans = config.DATA_DIR / "scans"
    if scans.is_dir():
        for p in scans.iterdir():
            if p.is_file():
                p.unlink()

    left = [p for p in (config.FILES_DIR, config.TRASH_DIR) for p in p.rglob("*")
            if p.is_file() and not p.name.startswith(".") and not vault.is_encrypted(p)]
    if left:
        log.warning("%d file(s) in files/ or trash/ aren't in the database, so they were left as they are "
                    "(unencrypted). Settings → Check library lists them.", len(left))
    vault.set_state("encrypted")
    progress.update(step="done")
    log.info("Library encrypted: %d documents.", len(rows))
