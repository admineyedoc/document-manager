"""Export a decrypted copy of the library: every document under its readable name, plus an unencrypted database.
Your way out if you ever need your documents without the app (or after a disaster, with only the recovery key).

    python -m app.export /some/folder             # documents (files/<year>/<name>, trash/) + documents.db
    python -m app.export /some/folder --no-db     # documents only

In Docker:  docker exec -it document-manager python -m app.export /data/export   (asks for the password)
The copy is NOT encrypted: put it somewhere safe and delete it when you're done.
Unlocks with the password (asked, or DM_PASSWORD) or the recovery key (DM_RECOVERY_KEY); the recovery key works
even if vault.json has been lost.
"""
import argparse
import sys
from pathlib import Path

from . import config, db, processor, vault


def export(out: Path, with_db: bool = True) -> tuple[int, list[str]]:
    out.mkdir(parents=True, exist_ok=True)
    con = db.connect(readonly=True)
    try:
        rows = con.execute("SELECT id, stored_path FROM documents WHERE stored_path IS NOT NULL").fetchall()
    finally:
        con.close()
    done, problems = 0, []
    for doc_id, rel in rows:
        src = processor.disk(rel)
        dest = out / rel
        try:
            data = vault.read_bytes(src)
        except (OSError, ValueError) as e:
            problems.append(f"#{doc_id} {rel}: {e}")
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        done += 1
    if with_db:
        target = out / "documents.db"
        target.unlink(missing_ok=True)
        con = db.connect()
        try:
            if vault.unlocked():
                con.execute("ATTACH DATABASE ? AS plain KEY ''", (str(target),))
                con.execute("SELECT sqlcipher_export('plain')")
                con.execute("DELETE FROM plain.settings WHERE key = 'anthropic_api_key'")  # secrets stay encrypted
                con.commit()
                con.execute("DETACH DATABASE plain")
            else:
                con.execute("VACUUM INTO ?", (str(target),))
                con.execute("ATTACH DATABASE ? AS plain", (str(target),))
                con.execute("DELETE FROM plain.settings WHERE key = 'anthropic_api_key'")
                con.commit()
                con.execute("DETACH DATABASE plain")
        finally:
            con.close()
    return done, problems


def main():
    ap = argparse.ArgumentParser(prog="python -m app.export", description=__doc__.split("\n\n")[0])
    ap.add_argument("folder", type=Path)
    ap.add_argument("--no-db", action="store_true", help="don't write the unencrypted database copy")
    args = ap.parse_args()
    folder = args.folder.resolve()
    if folder == config.DATA_DIR.resolve() or folder in config.DATA_DIR.resolve().parents:
        sys.exit("Choose a folder that isn't the library folder itself (a subfolder like /data/export is fine).")
    vault.unlock_for_cli()
    done, problems = export(folder, not args.no_db)
    print(f"Exported {done} document(s) to {folder}" + ("" if args.no_db else " (plus documents.db)"))
    for p in problems:
        print("  could not export:", p, file=sys.stderr)
    print("This copy is NOT encrypted. Delete it when you no longer need it.")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
