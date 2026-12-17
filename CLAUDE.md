# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Document Manager by bah software ("bah software" is always lowercase): a self-hosted FastAPI + SQLite app that reads, renames, files and searches personal documents. It ships only as a Docker image. README.md covers features, environment variables and a file-by-file layout.

Processing is **local-first**. Claude is a fallback for hard-to-read documents (`processor.needs_ai`), so new features must work without AI.

## Commands

```sh
docker compose up -d --build        # build and run at http://127.0.0.1:8765

# Run from source with a throwaway library (no tesseract installed = no OCR)
DM_DATA_DIR=/tmp/dm/data DM_WATCH_DIR=/tmp/dm/inbox DM_AI_MODE=off DM_PASSWORD=test-pass-123 .venv/bin/python -m app.main

# The only test suite: end to end, against a running server
DM_PASSWORD=test-pass-123 .venv/bin/python tests/smoke_test.py http://127.0.0.1:8765

# Regenerate the lock after editing requirements.in (never edit requirements.txt by hand)
pip-compile --strip-extras --no-emit-index-url requirements.in
```

- There is no linter, no unit tests and no way to run a single check. The smoke test prints PASS/FAIL per check; add new checks to its `checks` list.
- The smoke test adds documents, so use a fresh test library: leftovers from an earlier run cause file name collisions that fail the rename check. Its scan checks need Tesseract.
- `data/` and `inbox/` in the repo are git-ignored but may hold a real library. Never test against them or delete them.
- The `ai_mode` saved in Settings overrides `DM_AI_MODE`. With a copied library, also turn AI off through `PUT /api/settings`, and change its saved watch folders: imported files are removed from them.
- `.github/workflows/docker.yml` has many more end-to-end checks (setup, encryption, 2FA, tokens, share target, password reset) written as curl commands. Changes to auth, the vault or startup usually need a matching step there.
- The image installs `requirements.txt` with `--no-deps`, so an existing `.venv` can differ from what ships. Use a fresh venv to reproduce CI failures.

## Architecture

**Startup is gated by the password.** `lifecycle.py` moves from `locked` to `opening` to `ready`. The database key is wrapped by the admin password (`vault.py`), so after a restart nothing can touch the database, and the watcher, queue, backup and trash threads don't start, until someone signs in (or `DM_PASSWORD` is set). Credentials and 2FA data therefore live in `auth.json`, outside the database. `DM_AUTH=off` means no encryption, so code must handle both encrypted and plain libraries.

**Ingestion.** Uploads, camera scans (`scan.py`) and watch folders (`watcher.py`) all end in `processor.ingest`, which dedupes by SHA-256, stores the file in `incoming/` and queues it on a thread pool. `processor.process` then runs `extract` (text layer or OCR), `analyze` (local rules), optionally `ai`, and `file_document` (rename and move). "As-is" imports take the `process_asis` path: no AI, no rename, no change to the file.

**Library files.** `stored_path` is a logical path such as `files/2024/Invoice.pdf`; on disk the name is a keyed hash.
- Get the real path with `processor.disk()` or `abs_path()`, and read and write contents with `vault.read_bytes` / `vault.write_bytes`. Never open or write library files directly.
- Move files with `processor.move_file`, which records the move first so `finish_moves()` can complete it after a crash.
- Pass document names through `vault.shown()` when logging.

**Database (`db.py`).** `db.tx()` is the single serialized write connection; use `db.read()` (pooled, read-only) for queries so they don't wait for processing. Full-text search is kept in sync by triggers.

**Requests (`main.py`).** The `require_login` middleware handles sessions, Basic auth, API tokens, and the locked and opening states. Anything reachable before sign-in must be in `PUBLIC_PATHS`. Security-sensitive endpoints call `_browser_only` so that API tokens and Basic auth can't use them.

**Front end (`app/static/`).** Plain JavaScript with no build step. A strict CSP allows only the app's own script files; inline `<script>` blocks work only in pages served through `_page()`, which adds their hash. Inline event handlers are blocked.

## Changing the database schema

1. Add new `documents` columns to `SCHEMA` **before** `summary`. The long text columns must stay last, or every list query has to read and decrypt them.
2. Bump `SCHEMA_VERSION`; the upgrade rebuilds the table in `SCHEMA`'s column order.
3. Raise `MIN_READER` to the new version only if older releases would misread or damage the data. Older releases then refuse to open the library.

## Releases

Pushing to `main` publishes only `:edge`. Pushing a `vX.Y.Z` tag publishes `:latest` and a GitHub Release, and needs a matching `## [X.Y.Z]` section in CHANGELOG.md or CI fails. Major = manual steps when updating, minor = features, patch = fixes.
