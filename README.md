# Document Manager

A self-hosted web app that ingests PDFs and photos/scans of documents, reads them **on your own server**, renames
and files them by their contents, and lets you search everything.

It runs in **Docker** on any Linux server, NAS, or desktop with Docker (Intel/AMD or ARM). Everything is local; nothing
leaves the server unless the optional AI fallback is triggered.

## Install

### Docker Compose
```
docker compose up -d --build      # http://127.0.0.1:8765
```
- `./data` holds the library (database and filed documents) and `./inbox` is the scanner inbox.
  You can change both with `DM_LIBRARY=/path` and `DM_INBOX=/path`, for example to point the inbox at a network share your scanner saves to.
- For the AI fallback, put `ANTHROPIC_API_KEY=...` in a `.env` file next to `docker-compose.yml`. The `.env` file is git-ignored.
- The image includes Tesseract with English and French. Build with `--build-arg OCR_LANG_PACKS="tesseract-ocr-eng tesseract-ocr-deu"`
  for other languages, and set `DM_OCR_LANGS` to match.
- The container runs as UID 1000, so the `./data` and `./inbox` folders on the host must be writable by that user.

### Sign-in

On first launch the app asks you to create the admin account. To make sure only you can do that, the setup page
asks for a **setup code** that is printed in the container log (`docker compose logs document-manager`, or
`docker compose exec document-manager python -m app.auth status`). The password is stored only as a salted scrypt hash in
`auth.json` in the library folder; change it in ⚙ Settings → Sign-in.

- **Forgot the password:** `docker compose exec document-manager python -m app.auth reset` clears it, signs everyone out and
  prints a new setup code. No restart needed.
- **Password in config instead:** set `DM_PASSWORD` (and optionally `DM_USERNAME`). It then can't be changed in Settings.
  If you set it before this sign-in page existed, it keeps working: on first start it is saved (hashed), and you can
  then remove it from your compose file.
- **No sign-in at all:** `DM_AUTH=off`, only for a machine nobody else can reach.
- Scripts can sign in with HTTP Basic auth, e.g. `curl -u admin:… http://…/api/documents`.

> **Security:** use HTTPS (a reverse proxy, Cloudflare Tunnel, or Tailscale) whenever other devices reach the app.
> Five wrong passwords or setup codes from one address lock it out for 15 minutes.

Prebuilt multi-arch images (amd64 and arm64) are published to `ghcr.io/admineyedoc/document-manager`:

| Tag | What it is |
|---|---|
| `:latest` | the newest release, recommended |
| `:1` | the newest 1.x release; never jumps to a 2.0 that needs manual steps |
| `:1.0.0` | exactly that release; use it to pin or roll back |
| `:edge` | the current `main` branch; for testing, not for your library |

Release notes are in [CHANGELOG.md](CHANGELOG.md) and on the GitHub Releases page. The running version is shown at the
bottom of ⚙ Settings.

### Synology NAS
See **[synology/README.md](synology/README.md)**. It covers Container Manager setup, user IDs, HTTPS through the DSM reverse proxy,
access away from home with Tailscale (QuickConnect doesn't work for containers), and pointing your scanner at the NAS share.


### Backup and restore
In ⚙ Settings → **Backup**: daily database snapshots (on by default, at 02:00), "Back up now", a library check and
snapshot downloads. See **[docs/MAINTENANCE.md](docs/MAINTENANCE.md)** for what to back up, scheduled snapshots,
Synology Hyper Backup, and how to restore the whole library, the database, or a single document.

### Testing
`python tests/smoke_test.py http://127.0.0.1:8765` uploads generated sample documents and checks the results.
Run it against a test library, because it adds documents, e.g. `docker exec <container> python tests/smoke_test.py`; AI is switched off while it runs. GitHub Actions builds the Docker image and runs
this test on every push.

## What happens when you add a document

1. **Dedupe** – identical files (SHA-256) are detected and skipped.
2. **Text extraction (local)**
   - PDFs: embedded text layer via PyMuPDF.
   - Scanned PDF pages and images: OCR runs on the server with Tesseract, with no network.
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

The app watches the folder mounted at `/inbox` (`./inbox` with the compose file, the `Scans` share on a Synology). Any PDF or image saved there is imported.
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
zone, or put them in the inbox's `Import as-is/` subfolder. These imports:
- **The file is left untouched:** same bytes, same file name. It's only filed under `files/<year>/`.
- **No AI is used.**
- **Details come from what the file already has:** the title, summary, tags and sender come from the PDF's built-in
  metadata (Title, Subject, Keywords, Author) and the filename. The date comes from the filename: `2024-06-15`, `20240615`,
  `2024-06` and `2024` all work, and a month or year alone is narrowed to the exact day if the document text has a date that matches.
  Anything still missing is filled by the free, offline rules.
- **Text is indexed for search:** OCR runs on the server, and only for pages that have no text.

These documents get an **As-is** badge. In the detail view, *Re-analyze* turns one into a normal document and
renames it. *Restore as-is* puts the original name back.

## Scanning with a phone camera

Open the app in your phone's browser and tap the **camera** button. You can also use **Add documents ▾ → Scan with camera…**.

1. **Point the camera at a page.** A blue outline follows the page and turns green when it's steady. With **Auto ✓**
   the picture is taken by itself. Otherwise tap the shutter. Move to the next page and repeat, then tap **Done**.
2. **Check the pages.** Each page is found, straightened and cropped automatically. A page marked **Check** had no
   clear edges, so the whole photo is used. **Tap a page** to drag its corners (a magnifier shows the exact spot),
   rotate it, or preview the result. You can also add pictures from the photo library, and reorder or remove pages.
3. **Pick a look:** **Document** (white paper, black text; best for OCR and smallest), **Gray**, **Color** (paper
   whitened, colours kept) or **Photo** (untouched). The choice applies to all pages and is remembered. You can
   change single pages in the page editor.
4. **Tap Save document.** The pages become **one PDF**, which is read, renamed and filed like any other document.

Page detection and clean-up run on the server with OpenCV. Nothing leaves your network. Photos waiting to be saved
are kept in `scans/` in the data folder and deleted after a day.

**The live camera view needs HTTPS** (browsers only allow it on secure pages), so it works through your Cloudflare
address. On a plain `http://` LAN address, the camera button opens the phone's camera app instead. Auto-crop and
everything else still work. The live view captures video frames, which are a little less sharp than the camera
app's photos. For fine print, tap **Camera app** at the top of the live view.

To jump straight to the camera, bookmark or add **`/#scan`** on your server to your Home Screen.

## Deleting and the trash

Deleting a document moves it to the **Trash** (sidebar), and the message that appears has an **Undo** button.
In the trash you can **Restore** a document, with its details, or **Delete forever**. **Empty trash** clears it at once.
Documents are removed for good 30 days after they were deleted (`DM_TRASH_DAYS`). Adding a file that's in the trash again
brings it back. Trashed files live in the library's `trash/` folder, so backups include them.

## Searching

The **− / +** buttons above the results change the row size: **list** (one line per document, no thumbnails),
**compact**, **normal** and **large**. The browser remembers your choice.

- Full-text search (SQLite FTS5, stemmed) over title, sender, type, tags, summary, notes, the full document
  text, and the original filename. Words are prefix-matched and ANDed; use `"quotes"` for phrases.
- Filters: type, year, sender, tag, date range, amount range, "needs review".
- Press `/` to jump to the search box. Links like `/#doc=12` open a document directly.

## AI setup (optional)

Set `ANTHROPIC_API_KEY` in the container's environment (`.env` next to `docker-compose.yml`, or the Synology compose file), then restart the container.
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
| `DM_DATA_DIR` | `/data` | database, filed documents, thumbnails |
| `DM_HOST` | `0.0.0.0` | address inside the container |
| `DM_AUTH` | `on` | `off` disables sign-in entirely |
| `DM_PASSWORD` | *(none)* | optional: fixes the password in config instead of setting it on first launch. Changing it signs everyone out |
| `DM_USERNAME` | `admin` | username, used with `DM_PASSWORD` |
| `DM_SECRET_KEY` | *(random, saved as `data/session.key`)* | signs session cookies; set it only to manage the key yourself |
| `DM_PORT` | `8765` | |
| `DM_WATCH_DIR` | `/inbox` | default scanner inbox |
| `DM_OCR_ENGINE` | `tesseract` | `none` turns local OCR off |
| `DM_OCR_LANGS` | `eng+fra` | Tesseract languages; the image includes English and French |
| `DM_AI_MODE` | `auto` | initial mode: `off`, `auto`, `always` |
| `DM_AI_MODEL` | `claude-opus-5-5` | initial model; `claude-sonnet-5-5` or `claude-haiku-5-5` (cheapest). Once you pick one in Settings, that choice wins |
| `DM_WORKERS` | `2` | parallel processing threads |
| `DM_TRASH_DAYS` | `30` | days deleted documents stay in the trash before they're removed for good |

Thresholds (OCR DPI, confidence cut-offs) are in `app/config.py`.

## Layout

```
app/main.py       FastAPI routes + static UI
app/processor.py  pipeline: ingest → extract → analyze → (AI) → rename/file
app/extract.py    PDF text / OCR orchestration, thumbnails, straightening
app/ocr.py        Tesseract OCR + orientation detection
app/analyze.py    local classification & metadata rules, filename builder
app/ai.py         Claude fallback (structured output)
app/backup.py     database snapshots + library consistency check
app/db.py         SQLite schema, FTS5 search, facets
app/static/       single-page UI (no build step)
tests/            end-to-end smoke test
docs/             maintenance (backup/restore) guide
synology/         Container Manager project + setup guide
Dockerfile, docker-compose.yml, .github/workflows/docker.yml
data/, inbox/     library and scanner inbox for docker compose (git-ignored)
CHANGELOG.md      release notes; LICENSE (MIT)
```

## License

MIT. See [LICENSE](LICENSE).
