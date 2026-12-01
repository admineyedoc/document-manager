# Document Manager

A local web app that ingests PDFs and photos/scans of documents, reads them **on this Mac**, renames and files
them by their contents, and lets you search everything.

```
./run.sh          # opens http://127.0.0.1:8765
```

## What happens when you add a document

1. **Dedupe** – identical files (SHA-256) are detected and skipped.
2. **Text extraction (local)**
   - PDFs: embedded text layer via PyMuPDF.
   - Scanned PDF pages and images: Apple Vision OCR (on-device, no network).
   - Sideways / upside-down scans are detected from text geometry and **straightened in the stored file**
     (image rotated; PDF page `/Rotate` set losslessly).
3. **Analysis (local, rule-based)** – `app/analyze.py`
   - Type: invoice, receipt, bank / credit-card / investment statement, tax document, pay stub, utility bill,
     insurance, medical, contract, legal, vehicle, letter, manual, ID, report, other.
   - Date: labeled dates win ("Statement Date:", "Invoice Date:"); statement periods use the end date; tax forms use the tax year.
   - Sender: senders already in your library → well-known orgs → "Employer:/From:" labels → company-looking
     letterhead lines → web/email domain.
   - Amount (total / amount due / ending balance), account last-4, tags.
4. **AI fallback (only when needed)** – In *Automatic* mode, the document goes to Claude only if:
   - there is almost no readable text,
   - OCR confidence is under 60%, or
   - local analysis confidence is under 50%.
   Claude returns structured metadata, plus a transcription when OCR was poor. Modes: **Off / Automatic / Always** (⚙ Settings).
   You can also force it per document with **Re-analyze with AI**.
5. **Rename & file** – `data/files/<year>/<date>_<Sender>_<Type>[_<amount>].<ext>`,
   e.g. `2026-03-14_Acme-Plumbing-LLC_Invoice_1545.00.pdf`. Editing details in the UI renames the file again
   (uncheck "Rename file" to keep the name).

## Scanner inbox (ScanSnap or any scanner)

The app watches a folder, by default `~/Scanner Inbox`; change it in ⚙ Settings. Any PDF or image saved there is imported.
- **Waits for the scan to finish:** a file is imported only after its size has stopped changing for about 4 seconds, so multi-page scans arrive whole.
- **Clears the inbox:** imported files are removed from the inbox. Duplicates are skipped and removed too. A file that can't be imported goes to `Failed/`.
- **Subfolders work; temp files are skipped:** files in subfolders are imported. Hidden or temporary files (`.*`, `~*`) are ignored.
- **Nothing is lost while the app is off:** scans pile up in the folder and are imported at the next start.
- **The page updates itself:** an open browser tab refreshes on its own when new documents arrive.

ScanSnap Home setup: create a profile with **Save to** set to the inbox folder, **file format** PDF, and no linked
application. The file name doesn't matter, because the app renames each file.

## Importing documents that are already processed ("as-is")

Use **Add documents ▾**, then **Import files as-is…** or **Import a folder as-is…**. You can also drop files on the **Import as-is**
zone, or put them in `Scanner Inbox/Import as-is/`. These imports:
- **The file is left untouched:** same bytes, same file name. It's only filed under `files/<year>/`.
- **No AI is used.**
- **Details come from what the file already has:** the title, summary, tags and sender come from the PDF's built-in
  metadata (Title, Subject, Keywords, Author) and the filename. The date comes from the filename: `2024-06-15`, `20240615`,
  `2024-06` and `2024` all work, and a month or year alone is narrowed to the exact day if the document text has a date that matches.
  Anything still missing is filled by the free, offline rules.
- **Text is indexed for search:** OCR runs on this Mac, and only for pages that have no text.

These documents get an **As-is** badge. In the detail view, *Re-analyze* turns one into a normal document and
renames it. *Restore as-is* puts the original name back.

## Searching

- Full-text search (SQLite FTS5, stemmed) over title, sender, type, tags, summary, notes, the full document
  text, and the original filename. Words are prefix-matched and ANDed; use `"quotes"` for phrases.
- Filters: type, year, sender, tag, date range, amount range, "needs review".
- Press `/` to jump to the search box. Links like `/#doc=12` open a document directly.

## AI setup (optional)

Credentials are picked up from `ANTHROPIC_API_KEY` or an `ant auth login` profile. Restart the app after setting them.
Default model: `claude-opus-5-5` (change in Settings or with `DM_AI_MODEL`). Requests use server-side refusal fallbacks
(`fallbacks: "default"`). Without credentials, documents that need help are flagged **Review** instead.

## AI usage counter

Every Claude call is logged in the `ai_usage` table: model, input/output tokens and estimated cost.
Calls that are billed but return nothing usable (a refusal, a truncated answer) are logged too.
- The sidebar shows **AI this month**. Click it, or open ⚙ Settings, for a breakdown by month, all time and model.
- A document's detail view shows what its AI calls cost.
- `GET /api/usage` returns the same numbers as JSON.

Costs are estimated from the list prices in `MODEL_PRICING` (`app/config.py`). If a fallback model served the request,
that model's price is used. Your exact balance is in the Claude Console under Settings → Billing.

## Configuration (env vars)

| Var | Default | |
|---|---|---|
| `DM_DATA_DIR` | `./data` | database, filed documents, thumbnails |
| `DM_PORT` | `8765` | bound to 127.0.0.1 only |
| `DM_AI_MODE` | `auto` | initial mode: `off`, `auto`, `always` |
| `DM_AI_MODEL` | `claude-opus-5-5` | |
| `DM_WORKERS` | `2` | parallel processing threads |

Thresholds (OCR DPI, confidence cut-offs) are in `app/config.py`.

## Layout

```
app/main.py       FastAPI routes + static UI
app/processor.py  pipeline: ingest → extract → analyze → (AI) → rename/file
app/extract.py    PDF text / OCR orchestration, thumbnails, straightening
app/ocr.py        Apple Vision OCR + orientation detection
app/analyze.py    local classification & metadata rules, filename builder
app/ai.py         Claude fallback (structured output)
app/db.py         SQLite schema, FTS5 search, facets
app/static/       single-page UI (no build step)
data/             your library (git-ignored)
```
