"""Trash: deleting a document moves its file to <data>/trash/ and hides it from the library. It can be restored
for config.TRASH_DAYS days; after that it's removed for good (file, thumbnail and database row).

Every move records the new location (and where the file came from) in the database before the file moves, so an
interrupted move is finished at startup by processor.finish_moves().
"""
import logging
import shutil
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config, db, processor, vault

log = logging.getLogger(__name__)


class TrashError(Exception):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc)


def expires_at(deleted_at: str) -> datetime:
    return datetime.fromisoformat(deleted_at) + timedelta(days=config.TRASH_DAYS)


def move_to_trash(doc_id: int) -> dict:
    doc = db.get_document(doc_id, with_content=False)
    if not doc:
        raise TrashError("No such document")
    if doc["deleted_at"]:
        return doc
    if doc["status"] in ("queued", "processing"):
        raise TrashError("Document is still being processed")
    src = processor.abs_path(doc)
    dest_rel = Path("trash") / f"{doc_id}_{doc['stored_name'] or Path(doc['stored_path']).name}"
    processor.move_file(doc_id, doc["stored_path"], dest_rel, deleted_at=db.now(), trashed_from=doc["stored_path"])
    processor._prune_empty(src.parent)
    log.info("Moved #%s to the trash", doc_id)
    return db.get_document(doc_id, with_content=False)


def restore(doc_id: int) -> dict:
    doc = db.get_document(doc_id, with_content=False)
    if not doc:
        raise TrashError("No such document")
    if not doc["deleted_at"]:
        return doc
    target = Path(doc["trashed_from"] or Path("files") / "undated" / doc["stored_name"])
    rel, n = target, 2
    while processor.disk(rel).exists() or db.name_taken(str(rel), doc_id):
        rel = target.with_name(f"{target.stem}_{n}{target.suffix}")
        n += 1
    processor.move_file(doc_id, doc["stored_path"], rel, stored_name=rel.name, deleted_at=None, trashed_from=None)
    log.info("Restored #%s from the trash to %s", doc_id, vault.shown(rel))
    return db.get_document(doc_id, with_content=False)


def delete_forever(doc_id: int):
    doc = db.get_document(doc_id, with_content=False)
    if not doc:
        return
    if doc["status"] in ("queued", "processing") and not doc["deleted_at"]:
        raise TrashError("Document is still being processed")
    if doc["stored_path"]:
        processor.abs_path(doc).unlink(missing_ok=True)
    processor.thumb_path(doc_id).unlink(missing_ok=True)
    db.delete_document(doc_id)
    log.info("Deleted #%s permanently", doc_id)


def empty() -> int:
    docs = db.trashed_documents()
    for d in docs:
        delete_forever(d["id"])
    return len(docs)


def purge_expired() -> int:
    cutoff = (_now() - timedelta(days=config.TRASH_DAYS)).isoformat(timespec="seconds")
    docs = db.trashed_documents(deleted_before=cutoff)
    for d in docs:
        delete_forever(d["id"])
    if docs:
        log.info("Trash: removed %d document(s) older than %d days", len(docs), config.TRASH_DAYS)
    return len(docs)


def recover():
    """Startup: reconnect documents whose file was mid-move to or from the trash. (Moves are normally finished by
    processor.finish_moves(); this also covers moves interrupted by versions before 1.5.)"""
    for d in db.trashed_documents():
        if not processor.disk(d["stored_path"]).exists() and d["trashed_from"] \
                and processor.disk(d["trashed_from"]).exists():
            shutil.move(processor.disk(d["trashed_from"]), processor.disk(d["stored_path"]))
            log.info("Recovery: finished moving #%s to the trash", d["id"])
    if vault.active():
        return  # hidden names: the loop below can't read document ids from them
    for p in config.TRASH_DIR.glob("*_*"):  # restore interrupted: file still in the trash, record says restored
        doc_id = p.name.split("_", 1)[0]
        if not doc_id.isdigit():
            continue
        doc = db.get_document(int(doc_id), with_content=False)
        if doc and not doc["deleted_at"] and doc["stored_path"] \
                and not (config.DATA_DIR / doc["stored_path"]).exists():
            dest = config.DATA_DIR / doc["stored_path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(p, dest)
            log.info("Recovery: finished restoring #%s from the trash", doc["id"])


def start():
    """Purge expired trash at startup and then hourly."""
    def loop():
        while True:
            try:
                purge_expired()
            except Exception:
                log.exception("Trash clean-up failed")
            _stop.wait(3600)
    threading.Thread(target=loop, name="dm-trash", daemon=True).start()


_stop = threading.Event()
