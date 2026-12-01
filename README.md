# Document Manager

A local web app that ingests PDFs and photos/scans of documents, reads them **on this Mac**, renames and files
them by their contents, and lets you search everything.

Runs on **macOS**, **Linux** and in **Docker**. Everything is local; nothing leaves the machine
unless the optional AI fallback is triggered.

## Install

### macOS
```
./run.sh          # first run creates .venv; then opens http://127.0.0.1:8765
```
OCR uses Apple Vision, which is built in, so nothing else needs installing.

### Linux (Debian/Ubuntu; other distros have equivalent packages)
```
sudo apt install python3 python3-venv tesseract-ocr tesseract-ocr-osd tesseract-ocr-eng tesseract-ocr-fra
./run.sh
```
OCR uses Tesseract. Set the languages with `DM_OCR_LANGS`, e.g. `eng+fra`, and install a `tesseract-ocr-<lang>` pack for each one.

### Docker
```
docker compose up -d --build      # http://127.0.0.1:8765
```
- `./data` holds the library (database and filed documents) and `./inbox` is the scanner inbox.
  You can change both with `DM_LIBRARY=/path` and `DM_INBOX=/path`, for example to point the inbox at a network share your scanner saves to.
- For the AI fallback, put `ANTHROPIC_API_KEY=...` in a `.env` file next to `docker-compose.yml`. The `.env` file is git-ignored.
- The image includes Tesseract with English and French. Build with `--build-arg OCR_LANG_PACKS="tesseract-ocr-eng tesseract-ocr-deu"`
  for other languages, and set `DM_OCR_LANGS` to match.
- The container runs as UID 1000, so the `./data` and `./inbox` folders on the host must be writable by that user.

> **Security:** without `DM_PASSWORD` the app has **no login**. That's why the compose file only publishes it on `127.0.0.1`.
> To use it from other devices, set `DM_PASSWORD`, put HTTPS in front of it (reverse proxy), and don't expose it to the internet.

A prebuilt multi-arch image (amd64 and arm64) is published to `ghcr.io/admineyedoc/document-manager:latest` on every push to `main`.

### Synology NAS
See **[synology/README.md](synology/README.md)**. It covers Container Manager setup, user IDs, HTTPS through the DSM reverse proxy,
and pointing your scanner at the NAS share.


### Testing
`python tests/smoke_test.py http://127.0.0.1:8765` uploads generated sample documents and checks the results.
Run it against a test library, because it adds documents; AI is switched off while it runs. GitHub Actions builds the Docker image and runs
this test on every push.

## What happens when you add a document

1. **Dedupe** – identical files (SHA-256) are detected and skipped.
2. **Text extraction (local)**
   - PDFs: embedded text layer via PyMuPDF.
   - Scanned PDF pages and images: OCR runs on this machine, with no network. It uses Apple Vision on macOS and Tesseract
     on Linux/Docker. Choose the engine with `DM_OCR_ENGINE=auto|vision|tesseract|none`.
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
- **Stopping mid-import is safe:** unfinished documents resume at the next start. A scan the app was taking out of the inbox at that moment is put back and imported again.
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

## Scanning with a phone camera

Open the app in your phone's browser and tap the **camera** button. You can also use **Add documents ▾ → Scan with camera…**.
1. **Take a photo of each page.** You can also add pictures from the phone's photo library, then reorder or remove pages.
2. **Tap Save document.** The pages become **one PDF**, which is read, straightened, renamed and filed like any other document.

Photos are shrunk to about 2400px on the phone before uploading, which keeps it fast without hurting OCR.
To jump straight to the camera, bookmark or add **`http://<server>:8765/#scan`** to your Home Screen.

Your phone has to reach the server over the network. On a NAS or Docker server that's normal. If you run the app on
a Mac, it only accepts connections from that Mac. To use it from your phone, start it with
`DM_HOST=0.0.0.0 DM_PASSWORD=<password> ./run.sh`.

## Searching

- Full-text search (SQLite FTS5, stemmed) over title, sender, type, tags, summary, notes, the full document
  text, and the original filename. Words are prefix-matched and ANDed; use `"quotes"` for phrases.
- Filters: type, year, sender, tag, date range, amount range, "needs review".
- Press `/` to jump to the search box. Links like `/#doc=12` open a document directly.

## AI setup (optional)

Credentials are picked up from `ANTHROPIC_API_KEY` or an `ant auth login` profile. Restart the app after setting them.
Default model: `claude-opus-5-5`. In ⚙ Settings you can choose **Sonnet 5.5** (about half the cost) or **Haiku 5.5**
(roughly 40× cheaper than Opus, and fine for clear documents; Opus is best on poor scans and handwriting). Requests use server-side refusal fallbacks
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
| `DM_HOST` | `127.0.0.1` | `0.0.0.0` in Docker |
| `DM_PASSWORD` | *(none)* | enables a login (HTTP Basic auth); set it whenever other devices can reach the app |
| `DM_USERNAME` | `admin` | login name, used when `DM_PASSWORD` is set |
| `DM_PORT` | `8765` | |
| `DM_WATCH_DIR` | `~/Scanner Inbox` | default scanner inbox (`/inbox` in Docker) |
| `DM_OCR_ENGINE` | `auto` | `vision` (macOS), `tesseract`, or `none` |
| `DM_OCR_LANGS` | `eng` | Tesseract languages, e.g. `eng+fra` |
| `DM_AI_MODE` | `auto` | initial mode: `off`, `auto`, `always` |
| `DM_AI_MODEL` | `claude-opus-5-5` | initial model; `claude-sonnet-5-5` or `claude-haiku-5-5` (cheapest). Once you pick one in Settings, that choice wins |
| `DM_WORKERS` | `2` | parallel processing threads |

Thresholds (OCR DPI, confidence cut-offs) are in `app/config.py`.

## Layout

```
app/main.py       FastAPI routes + static UI
app/processor.py  pipeline: ingest → extract → analyze → (AI) → rename/file
app/extract.py    PDF text / OCR orchestration, thumbnails, straightening
app/ocr.py        OCR engines (Apple Vision / Tesseract) + orientation detection
app/analyze.py    local classification & metadata rules, filename builder
app/ai.py         Claude fallback (structured output)
app/db.py         SQLite schema, FTS5 search, facets
app/static/       single-page UI (no build step)
tests/            end-to-end smoke test
synology/         Container Manager project + setup guide
Dockerfile, docker-compose.yml, .github/workflows/docker.yml
data/             your library (git-ignored)
```
