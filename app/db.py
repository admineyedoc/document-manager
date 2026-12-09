"""SQLite storage with an FTS5 full-text index over document metadata and content."""
import logging
import re
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

import sqlcipher3.dbapi2 as sqlite3  # SQLite with SQLCipher encryption; plain SQLite when no key is set

from . import config, vault

_lock = threading.RLock()        # the shared write connection
_pool_lock = threading.Lock()   # the idle read connections
log = logging.getLogger(__name__)

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS documents (
    id              INTEGER PRIMARY KEY,
    sha256          TEXT UNIQUE NOT NULL,
    original_name   TEXT NOT NULL,
    stored_name     TEXT,
    stored_path     TEXT,
    ext             TEXT,
    size            INTEGER,
    pages           INTEGER,
    title           TEXT,
    doc_type        TEXT,
    correspondent   TEXT,
    doc_date        TEXT,      -- YYYY-MM-DD
    amount          REAL,
    account         TEXT,      -- last 4 digits only
    tags            TEXT,      -- comma separated
    status          TEXT NOT NULL DEFAULT 'queued',  -- queued|processing|done|error
    method          TEXT,      -- text|ocr|mixed (+ai)
    confidence      REAL,
    ocr_confidence  REAL,
    ai_used         INTEGER NOT NULL DEFAULT 0,
    ai_reason       TEXT,
    needs_review    INTEGER NOT NULL DEFAULT 0,
    error           TEXT,
    import_mode     TEXT,      -- NULL = analyze, 'asis' = keep as-is
    deleted_at      TEXT,      -- when it was moved to the trash
    trashed_from    TEXT,      -- where it was before
    moving_from     TEXT,      -- set while a file moves (rename, trash, restore), so recover() can finish it
    source          TEXT,      -- name of the watch folder ("share") it came from; NULL = inbox or upload
    source_tags     TEXT,      -- that folder's tags (comma separated), kept through re-analysis
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    -- Long text last: SQLite reads a row's columns in order, so any column stored after the full text
    -- would make every filter or list query read (and decrypt) all of that text's overflow pages.
    summary         TEXT,
    notes           TEXT,
    content         TEXT       -- full extracted text
);
CREATE INDEX IF NOT EXISTS idx_docs_date ON documents(doc_date);
CREATE INDEX IF NOT EXISTS idx_docs_type ON documents(doc_type);
CREATE INDEX IF NOT EXISTS idx_docs_corr ON documents(correspondent);
CREATE INDEX IF NOT EXISTS idx_docs_updated ON documents(updated_at);

CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts USING fts5(
    title, correspondent, doc_type, tags, summary, notes, content, original_name,
    content='documents', content_rowid='id', tokenize='porter unicode61', prefix='2 3'
);
CREATE TRIGGER IF NOT EXISTS docs_ai AFTER INSERT ON documents BEGIN
  INSERT INTO documents_fts(rowid, title, correspondent, doc_type, tags, summary, notes, content, original_name)
  VALUES (new.id, new.title, new.correspondent, new.doc_type, new.tags, new.summary, new.notes, new.content, new.original_name);
END;
CREATE TRIGGER IF NOT EXISTS docs_ad AFTER DELETE ON documents BEGIN
  INSERT INTO documents_fts(documents_fts, rowid, title, correspondent, doc_type, tags, summary, notes, content, original_name)
  VALUES ('delete', old.id, old.title, old.correspondent, old.doc_type, old.tags, old.summary, old.notes, old.content, old.original_name);
END;
CREATE TRIGGER IF NOT EXISTS docs_au AFTER UPDATE OF title, correspondent, doc_type, tags, summary, notes, content,
    original_name ON documents BEGIN  -- status and other bookkeeping updates leave the index alone
  INSERT INTO documents_fts(documents_fts, rowid, title, correspondent, doc_type, tags, summary, notes, content, original_name)
  VALUES ('delete', old.id, old.title, old.correspondent, old.doc_type, old.tags, old.summary, old.notes, old.content, old.original_name);
  INSERT INTO documents_fts(rowid, title, correspondent, doc_type, tags, summary, notes, content, original_name)
  VALUES (new.id, new.title, new.correspondent, new.doc_type, new.tags, new.summary, new.notes, new.content, new.original_name);
END;

CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS ai_usage (
    id              INTEGER PRIMARY KEY,
    doc_id          INTEGER,            -- kept even if the document is later deleted
    model           TEXT,
    input_tokens    INTEGER NOT NULL DEFAULT 0,
    output_tokens   INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens  INTEGER NOT NULL DEFAULT 0,
    cost_usd        REAL,               -- estimate; NULL if the model's price is unknown
    ok              INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_usage_date ON ai_usage(created_at);
CREATE INDEX IF NOT EXISTS idx_usage_doc ON ai_usage(doc_id);
"""

LIST_COLUMNS = ("id, original_name, stored_name, stored_path, ext, size, pages, title, doc_type, correspondent, "
                "doc_date, amount, account, tags, summary, status, method, confidence, ocr_confidence, "
                "ai_used, ai_reason, needs_review, error, import_mode, deleted_at, trashed_from, source, created_at, updated_at")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path=None, readonly=False, **kw) -> sqlite3.Connection:
    """Open the library database (or a snapshot of it), with the encryption key when the library is encrypted.
    Raises vault.Locked while the library is locked."""
    path = path or config.DB_PATH
    if vault.exists() and not vault.unlocked():
        raise vault.Locked("The library is locked")
    target = f"file:{path}?mode=ro" if readonly else str(path)
    conn = sqlite3.connect(target, uri=readonly, **kw)
    if vault.unlocked():
        conn.execute(f"PRAGMA key = \"x'{vault.db_key_hex()}'\"")
    conn.execute("PRAGMA temp_store=MEMORY")  # sorts and temporary indexes never spill to disk unencrypted
    return conn


def _connect() -> sqlite3.Connection:
    conn = connect(timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


_conn = None
_readers: list = []      # idle read-only connections, reused (WAL lets them run alongside writes)
_reader_gen = 0          # bumped by close(), so connections opened before it are dropped on return


def close():
    """Close the shared connections (the next use reopens them); used when the database file is replaced."""
    global _conn, _reader_gen
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None
    with _pool_lock:
        _reader_gen += 1
        idle, _readers[:] = list(_readers), []
    for _, conn in idle:
        conn.close()


@contextmanager
def tx():
    """Serialized access to a single shared connection, for anything that writes."""
    global _conn
    with _lock:
        if _conn is None:
            _conn = _connect()
        try:
            yield _conn
            _conn.commit()
        except Exception:
            _conn.rollback()
            raise


@contextmanager
def read():
    """A connection for read-only queries (search, lists, counts). Unlike tx() it doesn't wait for other
    requests or the processor: each concurrent reader gets its own connection and sees the last commit."""
    with _pool_lock:
        gen = _reader_gen
        conn = _readers.pop()[1] if _readers else None
    if conn is None:
        conn = _connect()
        conn.execute("PRAGMA query_only=ON")
    ok = False
    try:
        yield conn
        ok = True
    finally:
        if conn.in_transaction:
            conn.rollback()
        with _pool_lock:
            if ok and gen == _reader_gen and len(_readers) < 8:
                _readers.append((gen, conn))
                conn = None
        if conn is not None:
            conn.close()


INDEX_DELETED = "CREATE INDEX IF NOT EXISTS idx_docs_deleted ON documents(deleted_at)"  # after the column exists
SCHEMA_VERSION = 2  # PRAGMA user_version; 1 = content-last row layout, FTS prefix index, narrower update trigger;
                    # 2 = source, source_tags (added by the table rebuild, so they stay before the long text)

# Downgrade guard. A library records the oldest database format whose code can still use it safely (setting
# "schema_min_reader"); an older version refuses to open it instead of misreading or damaging it.
# When a release changes the database:
# - an addition older code simply ignores (a new column, table, index or setting): bump SCHEMA_VERSION only.
#   Older versions keep working with the library, as every change up to format 2 did (tested back to 2.0.0).
# - a change older code would get wrong (a column's meaning changes, data moves elsewhere, ...): bump SCHEMA_VERSION
#   AND set MIN_READER to the new SCHEMA_VERSION, so versions before it refuse the library from then on.
MIN_READER = 2


class TooNew(RuntimeError):
    """The library was last used by a newer version, in a format this version can't safely use."""


def _check_not_too_new(c):
    """Before anything is changed: refuse a library a newer version made incompatible."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'").fetchone():
        return  # a new library
    row = c.execute("SELECT value FROM settings WHERE key='schema_min_reader'").fetchone()
    need = int(row[0]) if row and str(row[0]).isdigit() else 0
    if need > SCHEMA_VERSION:
        have = c.execute("PRAGMA user_version").fetchone()[0]
        raise TooNew(
            f"This library was last opened by a newer version of Document Manager (database format {have}), which "
            f"this older version (format {SCHEMA_VERSION}) can't use safely, so it wasn't opened and nothing was "
            "changed. Install the newer version again (e.g. the :latest image), or restore a backup made with "
            "this version")


def init():
    with tx() as c:
        _check_not_too_new(c)
        newer = c.execute("PRAGMA user_version").fetchone()[0] > SCHEMA_VERSION
        if newer:
            log.warning("This library was last used by a newer version of Document Manager (database format %s); "
                        "it's compatible, so it opens, but that version's newer features aren't available here.",
                        c.execute("PRAGMA user_version").fetchone()[0])
        c.executescript(SCHEMA)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(documents)")}
        if "import_mode" not in cols:  # added after the first release
            c.execute("ALTER TABLE documents ADD COLUMN import_mode TEXT")  # NULL = analyze, 'asis' = keep as-is
        if "deleted_at" not in cols:  # trash (1.4.0): when it was moved to the trash, and where it came from
            c.execute("ALTER TABLE documents ADD COLUMN deleted_at TEXT")
            c.execute("ALTER TABLE documents ADD COLUMN trashed_from TEXT")
        if "moving_from" not in cols:  # set while a file moves (rename, trash, restore), so recover() can finish it
            c.execute("ALTER TABLE documents ADD COLUMN moving_from TEXT")
        c.execute(INDEX_DELETED)
        if c.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
            _upgrade_layout(c)
        if not newer:  # the newest version to use this library says which older ones still may
            c.execute("INSERT INTO settings(key, value) VALUES('schema_min_reader', ?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(MIN_READER),))
    with tx() as c:
        c.execute("PRAGMA optimize=0x10002")  # refresh query-planner statistics where they are missing or stale


def _upgrade_layout(c):
    """Rebuild the documents table with the long text columns last and the full-text index with prefix
    support (both make search much faster), in one transaction. Ids are kept."""
    log.info("Upgrading the library's search index. This runs once and can take a minute for a large library.")
    want = re.search(r"CREATE TABLE IF NOT EXISTS documents \((.*?)\n\);", SCHEMA, re.S).group(0)
    names = [r["name"] for r in c.execute("PRAGMA table_info(documents)")]
    order = re.findall(r"^    (\w+)\s", want, re.M)
    if set(names) - set(order):
        raise RuntimeError(f"Unexpected columns in documents: {set(names) - set(order)}")
    steps = ["DROP TABLE IF EXISTS documents_fts"] + [f"DROP TRIGGER IF EXISTS {t}" for t in ("docs_ai", "docs_ad", "docs_au")]
    if names != order:
        steps += [want.replace("IF NOT EXISTS documents", "documents_new"),
                  f"INSERT INTO documents_new({', '.join(names)}) SELECT {', '.join(names)} FROM documents",
                  "DROP TABLE documents",
                  "ALTER TABLE documents_new RENAME TO documents"]
    steps += [SCHEMA.replace("PRAGMA journal_mode=WAL;", ""), INDEX_DELETED,  # indexes, full-text table, triggers
              "INSERT INTO documents_fts(documents_fts) VALUES('rebuild')",
              "INSERT INTO documents_fts(documents_fts) VALUES('optimize')",
              f"PRAGMA user_version={SCHEMA_VERSION}"]
    c.commit()
    c.executescript("BEGIN IMMEDIATE;\n" + ";\n".join(x.strip().rstrip(";") for x in steps) + ";\nCOMMIT;")
    log.info("Search index upgraded")


def row_to_dict(row) -> dict | None:
    return dict(row) if row is not None else None


# ---------- settings ----------

def get_setting(key: str, default=None):
    with tx() as c:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_setting(key: str, value: str):
    with tx() as c:
        c.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


# ---------- documents ----------

def insert_document(**fields) -> int:
    fields.setdefault("created_at", now())
    fields.setdefault("updated_at", fields["created_at"])
    cols = ", ".join(fields)
    qs = ", ".join("?" for _ in fields)
    with tx() as c:
        cur = c.execute(f"INSERT INTO documents({cols}) VALUES({qs})", tuple(fields.values()))
        return cur.lastrowid


UPDATABLE = {
    "stored_name", "stored_path", "pages", "title", "doc_type", "correspondent", "doc_date", "amount",
    "account", "tags", "summary", "notes", "content", "status", "method", "confidence", "ocr_confidence",
    "ai_used", "ai_reason", "needs_review", "error", "import_mode", "deleted_at", "trashed_from", "moving_from",
    "source", "source_tags",
}


def update_document(doc_id: int, **fields):
    bad = set(fields) - UPDATABLE
    if bad:
        raise ValueError(f"Not updatable: {bad}")
    if not fields:
        return
    fields["updated_at"] = now()
    sets = ", ".join(f"{k}=?" for k in fields)
    with tx() as c:
        c.execute(f"UPDATE documents SET {sets} WHERE id=?", (*fields.values(), doc_id))


def get_document(doc_id: int, with_content=True) -> dict | None:
    cols = "*" if with_content else LIST_COLUMNS
    with read() as c:
        return row_to_dict(c.execute(f"SELECT {cols} FROM documents WHERE id=?", (doc_id,)).fetchone())


def get_by_hash(sha: str) -> dict | None:
    with tx() as c:
        return row_to_dict(c.execute(f"SELECT {LIST_COLUMNS} FROM documents WHERE sha256=?", (sha,)).fetchone())


def delete_document(doc_id: int):
    with tx() as c:
        c.execute("DELETE FROM documents WHERE id=?", (doc_id,))


def pending_ids() -> list[int]:
    with tx() as c:
        return [r["id"] for r in c.execute(
            "SELECT id FROM documents WHERE status IN ('queued','processing') AND deleted_at IS NULL ORDER BY id")]


def pending_documents() -> list[dict]:
    with tx() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, sha256, ext, size, original_name, stored_path FROM documents "
            "WHERE status IN ('queued','processing') AND deleted_at IS NULL ORDER BY id")]


def moving_documents() -> list[dict]:
    with tx() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, stored_path, moving_from FROM documents WHERE moving_from IS NOT NULL")]


def stored_paths() -> set[str]:
    with tx() as c:
        return {r["stored_path"] for r in c.execute("SELECT stored_path FROM documents WHERE stored_path IS NOT NULL")}


def trashed_documents(deleted_before: str | None = None) -> list[dict]:
    """Documents in the trash; with deleted_before (ISO time), only those moved there before it."""
    sql = "SELECT id, stored_path, trashed_from, deleted_at FROM documents WHERE deleted_at IS NOT NULL"
    args: tuple = ()
    if deleted_before:
        sql += " AND deleted_at < ?"
        args = (deleted_before,)
    with tx() as c:
        return [dict(r) for r in c.execute(sql + " ORDER BY id", args)]


def known_correspondents() -> list[str]:
    with tx() as c:
        return [r["correspondent"] for r in c.execute(
            "SELECT correspondent, COUNT(*) n FROM documents WHERE correspondent IS NOT NULL AND deleted_at IS NULL "
            "AND correspondent != '' GROUP BY correspondent ORDER BY n DESC")]


def rename_source(old: str, new: str):
    """A watch folder was renamed in Settings: its documents follow it."""
    with tx() as c:
        c.execute("UPDATE documents SET source=? WHERE source=?", (new, old))


def source_counts() -> dict[str, int]:
    """Documents (not in the trash) per folder name."""
    with read() as c:
        return {r["source"]: r["n"] for r in c.execute(
            "SELECT source, COUNT(*) AS n FROM documents WHERE source IS NOT NULL AND deleted_at IS NULL GROUP BY source")}


def clear_source(name: str) -> int:
    """A folder was deleted: its documents (also those in the trash) are no longer in any folder."""
    with tx() as c:
        return c.execute("UPDATE documents SET source=NULL WHERE source=?", (name,)).rowcount


def name_taken(stored_path: str, exclude_id: int | None = None) -> bool:
    with tx() as c:
        r = c.execute("SELECT id FROM documents WHERE stored_path=? AND id IS NOT ?",
                      (stored_path, exclude_id)).fetchone()
    return r is not None


_token_re = re.compile(r"[\w\-'.@]+", re.UNICODE)


def fts_query(text: str) -> str | None:
    """Turn free text into a safe FTS5 query: every word must match (prefix match on each).
    Phrases in double quotes are kept as exact phrases."""
    parts = []
    for phrase in re.findall(r'"([^"]+)"', text):
        words = _token_re.findall(phrase)
        if words:
            parts.append('"' + " ".join(w.replace('"', "") for w in words) + '"')
    rest = re.sub(r'"[^"]*"', " ", text)
    for w in _token_re.findall(rest):
        w = w.strip(".'-")
        if w:
            parts.append('"' + w.replace('"', "") + '"*')
    return " ".join(parts) or None


def search(q=None, doc_type=None, correspondent=None, tag=None, date_from=None, date_to=None,
           min_amount=None, max_amount=None, status=None, needs_review=None, source=None,
           sort="date_desc", limit=50, offset=0, trash=False, ids_only=False, unfiled=False) -> dict:
    """trash=False: the library; trash=True: only documents in the trash.
    unfiled: only documents not in any sidebar folder (the All documents view).
    ids_only: every matching id (no paging), for "select all"."""
    where, params = ["d.deleted_at IS NOT NULL" if trash else "d.deleted_at IS NULL"], []
    join = ""
    order = {
        "date_desc": "d.doc_date IS NULL, d.doc_date DESC, d.id DESC",
        "date_asc": "d.doc_date IS NULL, d.doc_date ASC, d.id ASC",
        "added_desc": "d.id DESC",
        "amount_desc": "d.amount IS NULL, d.amount DESC",
        "title": "d.title COLLATE NOCASE",
        "deleted": "d.deleted_at DESC, d.id DESC",  # the trash view
    }.get(sort, "d.doc_date DESC")

    fq = fts_query(q) if q else None
    if fq:
        join = "JOIN documents_fts f ON f.rowid = d.id"
        where.append("documents_fts MATCH ?")
        params.append(fq)
        if sort == "relevance" or not sort:
            # bm25 weights: title, correspondent, type, tags, summary, notes, content, filename
            order = "bm25(documents_fts, 8.0, 6.0, 3.0, 5.0, 2.0, 2.0, 1.0, 2.0)"
    if doc_type:
        where.append("d.doc_type = ?"); params.append(doc_type)
    if correspondent:
        where.append("d.correspondent = ?"); params.append(correspondent)
    if tag:
        where.append("(',' || REPLACE(LOWER(d.tags), ', ', ',') || ',') LIKE ?")
        params.append(f"%,{tag.lower()},%")
    if date_from:
        where.append("d.doc_date >= ?"); params.append(date_from)
    if date_to:
        where.append("d.doc_date <= ?"); params.append(date_to)
    if min_amount is not None:
        where.append("d.amount >= ?"); params.append(min_amount)
    if max_amount is not None:
        where.append("d.amount <= ?"); params.append(max_amount)
    if status:
        where.append("d.status = ?"); params.append(status)
    if needs_review:
        where.append("d.needs_review = 1")
    if source:
        where.append("d.source = ?"); params.append(source)
    elif unfiled:
        where.append("d.source IS NULL")

    cols = ", ".join(f"d.{c.strip()}" for c in LIST_COLUMNS.split(","))
    wsql = "WHERE " + " AND ".join(where)
    if ids_only:
        with read() as c:
            return {"ids": [r[0] for r in c.execute(f"SELECT d.id FROM documents d {join} {wsql} ORDER BY {order}", params)]}
    with read() as c:
        total = c.execute(f"SELECT COUNT(*) FROM documents d {join} {wsql}", params).fetchone()[0]
        rows = [dict(r) for r in c.execute(
            f"SELECT {cols} FROM documents d {join} {wsql} ORDER BY {order} LIMIT ? OFFSET ?",
            (*params, limit, offset))]
        snippets = {}
        if fq and rows:
            # Snippets only for the page being returned: snippet() re-reads and re-tokenizes a document's
            # whole text, so computing it in the query above would do that for every match before sorting.
            ids = [r["id"] for r in rows]
            snippets = dict(c.execute(
                "SELECT rowid, snippet(documents_fts, 6, '<mark>', '</mark>', ' … ', 18) FROM documents_fts "
                f"WHERE documents_fts MATCH ? AND rowid IN ({','.join('?' * len(ids))})", (fq, *ids)).fetchall())
    for r in rows:
        r["snippet"] = snippets.get(r["id"])
    return {"total": total, "items": rows}


def facets() -> dict:
    with read() as c:
        types = [dict(r) for r in c.execute(
            "SELECT doc_type AS value, COUNT(*) AS count FROM documents WHERE doc_type IS NOT NULL AND deleted_at IS NULL "
            "GROUP BY doc_type ORDER BY count DESC")]
        corrs = [dict(r) for r in c.execute(
            "SELECT correspondent AS value, COUNT(*) AS count FROM documents WHERE correspondent IS NOT NULL AND deleted_at IS NULL "
            "AND correspondent != '' GROUP BY correspondent ORDER BY count DESC, value LIMIT 200")]
        years = [dict(r) for r in c.execute(
            "SELECT substr(doc_date,1,4) AS value, COUNT(*) AS count FROM documents WHERE doc_date IS NOT NULL AND deleted_at IS NULL "
            "GROUP BY value ORDER BY value DESC")]
        tag_counts: dict[str, int] = {}
        for r in c.execute("SELECT tags FROM documents WHERE tags IS NOT NULL AND tags != '' AND deleted_at IS NULL"):
            for t in {t.strip().lower() for t in r["tags"].split(",") if t.strip()}:
                tag_counts[t] = tag_counts.get(t, 0) + 1
        stats = dict(c.execute(
            "SELECT SUM(deleted_at IS NULL) AS total, SUM(status IN ('queued','processing') AND deleted_at IS NULL) AS pending, "
            "SUM(status='error' AND deleted_at IS NULL) AS errors, SUM(needs_review AND deleted_at IS NULL) AS review, "
            "SUM(ai_used) AS ai, SUM(deleted_at IS NOT NULL) AS trash FROM documents"
        ).fetchone())
    tags = sorted(({"value": k, "count": v} for k, v in tag_counts.items()), key=lambda x: (-x["count"], x["value"]))
    return {"types": types, "correspondents": corrs, "years": years, "tags": tags[:100],
            "stats": {k: (v or 0) for k, v in stats.items()}}


# ---------- AI usage ----------

def record_ai_usage(doc_id: int, model: str, input_tokens: int, output_tokens: int,
                    cache_write_tokens: int, cache_read_tokens: int, cost_usd: float | None, ok: bool):
    with tx() as c:
        c.execute("INSERT INTO ai_usage(doc_id, model, input_tokens, output_tokens, cache_write_tokens, "
                  "cache_read_tokens, cost_usd, ok, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                  (doc_id, model, input_tokens, output_tokens, cache_write_tokens, cache_read_tokens,
                   cost_usd, int(ok), now()))


_USAGE_SUM = ("COUNT(*) AS calls, COALESCE(SUM(input_tokens + cache_write_tokens + cache_read_tokens), 0) AS input_tokens, "
              "COALESCE(SUM(output_tokens), 0) AS output_tokens, COALESCE(SUM(cost_usd), 0) AS cost_usd, "
              "SUM(cost_usd IS NULL) AS unpriced_calls, SUM(ok = 0) AS failed_calls")


def ai_usage_summary() -> dict:
    month_start = datetime.now(timezone.utc).strftime("%Y-%m-01")
    with read() as c:
        total = dict(c.execute(f"SELECT {_USAGE_SUM} FROM ai_usage").fetchone())
        month = dict(c.execute(f"SELECT {_USAGE_SUM} FROM ai_usage WHERE created_at >= ?", (month_start,)).fetchone())
        by_model = [dict(r) for r in c.execute(
            f"SELECT model, {_USAGE_SUM} FROM ai_usage GROUP BY model ORDER BY cost_usd DESC")]
    fix = lambda d: {k: (v or 0) for k, v in d.items()}
    return {"all_time": fix(total), "this_month": fix(month), "month_start": month_start,
            "by_model": [fix(m) | {"model": m["model"]} for m in by_model]}


def ai_usage_for_document(doc_id: int) -> dict:
    with read() as c:
        return {k: (v or 0) for k, v in dict(c.execute(
            f"SELECT {_USAGE_SUM} FROM ai_usage WHERE doc_id=?", (doc_id,)).fetchone()).items()}


def changes() -> dict:
    with read() as c:
        r = c.execute("SELECT COUNT(*) AS total, MAX(updated_at) AS last FROM documents").fetchone()
    return {"total": r["total"], "last": r["last"]}
