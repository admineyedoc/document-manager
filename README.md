<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/logo-dark.svg">
    <img src="docs/logo.svg" alt="Document Manager by bah software" width="380">
  </picture>
</p>

# Document Manager by bah software

**Document Manager** is a self-hosted web app from **bah software**. It ingests PDFs and photos/scans of documents,
reads them **on your own server**, renames and files them by their contents, and lets you search everything.

It runs in **Docker** on any Linux server, NAS, or desktop with Docker (Intel/AMD or ARM). Everything is local; nothing
leaves the server unless the optional AI fallback is triggered.

## Install

### Docker Compose
```
docker compose up -d --build      # http://127.0.0.1:8765
```
- The container uses host networking (`network_mode: host`) and listens on `127.0.0.1:8765` only. To reach it from
  other devices, set `DM_HOST=0.0.0.0` (see Sign-in below first); `DM_PORT` changes the port. On Docker Desktop
  (Mac/Windows), turn on Settings → Resources → Network → **Enable host networking** first (Docker Desktop 4.34+).
- `./data` holds the library (database and filed documents) and `./inbox` is the scanner inbox.
  You can change both with `DM_LIBRARY=/path` and `DM_INBOX=/path`, for example to point the inbox at a network share your scanner saves to.
- For the AI fallback, add your Anthropic API key in the app: ⚙ Settings → AI assistance.
- The image includes Tesseract with English and French. Build with `--build-arg OCR_LANG_PACKS="tesseract-ocr-eng tesseract-ocr-deu"`
  for other languages, and set `DM_OCR_LANGS` to match.
- The container runs as UID 1000, so the `./data` and `./inbox` folders on the host must be writable by that user.

### Sign-in

On first launch the app asks you to create the admin account. From a browser on your **home network** (a private
address, directly or through the NAS's own reverse proxy), you just choose a username and password. From anywhere
else, such as through Cloudflare, the setup page also asks for a **setup code** that is printed in the container log
(`docker compose logs document-manager`, or `docker compose exec document-manager python -m app.auth status`), so
only someone with access to the server can create the account. If you forward the app's port straight to the
internet (not recommended), set `DM_SETUP_LAN=off` so the code is always required. The password is stored only as a salted scrypt hash in
`auth.json` in the library folder; change it in ⚙ Settings → Sign-in.

- **Forgot the password:** `docker compose exec document-manager python -m app.auth reset` clears it, signs everyone out and
  prints a new setup code. No restart needed. Setting the new password also needs your **recovery key** (see below).
- **Password in config instead:** set `DM_PASSWORD` (and optionally `DM_USERNAME`). It then can't be changed in Settings.
  If you set it before this sign-in page existed, it keeps working: on first start it is saved (hashed), and you can
  then remove it from your compose file.
- **No sign-in at all:** `DM_AUTH=off`, only for a machine nobody else can reach. The library is then **not encrypted**,
  and an already-encrypted library refuses to start this way.
- Scripts can sign in with HTTP Basic auth, e.g. `curl -u admin:… http://…/api/documents`, until two-factor sign-in
  is turned on. After that they need an API token (below).

#### Two-factor sign-in and API tokens

In ⚙ Settings → Sign-in → **Two-factor & API tokens…** (your password is asked again for every change):
- **Authenticator app:** scan the QR code with Google Authenticator, 1Password, Authy, Microsoft Authenticator or
  similar, and enter the 6-digit code to turn it on.
- **Passkeys & security keys:** Face ID, Touch ID, Windows Hello, a YubiKey… A passkey works only at the address you
  created it on (e.g. `docs.example.com`), and only over HTTPS. Add one per device or address.
- Either one is enough at sign-in. Turning a second factor on signs out every other browser.
- **Recovery codes:** 10 one-time codes, shown when two-factor sign-in is turned on. Each one replaces a code once if
  you lose your phone or key. **New codes…** replaces them.
- **Lost everything:** `docker exec document-manager python -m app.auth disable-2fa` turns two-factor sign-in off.
- **API tokens for scripts:** once two-factor sign-in is on, the password alone (HTTP Basic) is refused. Create a
  token per script and send it as `Authorization: Bearer dmt_…`
  (`curl -H "Authorization: Bearer $TOKEN" http://…/api/documents`). Tokens are shown once and stored only as a hash.
  They can unlock the encrypted library after a restart, but can't change the password, two-factor settings or
  tokens, or read the recovery key. Revoke a token to cut it off.

> **Security:** use HTTPS (a reverse proxy, Cloudflare Tunnel, or Tailscale) whenever other devices reach the app.
> Five wrong passwords or setup codes from one address lock it out for 15 minutes.

#### What's reachable before sign-in

Only the sign-in and setup pages, the app icons and install files, and `/healthz` (which tells outsiders just
`{"ok":true}`; the version and state are shown only inside the container and to a signed-in browser). The
version isn't shown anywhere before sign-in. Every page sends a strict Content-Security-Policy, so text from a
document can never run as code in the page, plus `nosniff`, framing and referrer protection.

The failed-sign-in limit (5 per 15 minutes) counts by visitor address. Behind Cloudflare, the address Cloudflare
reports is used. A forwarding header (`X-Forwarded-For`) is believed only from a proxy on a private network, such
as cloudflared or DSM's reverse proxy, so someone reaching the app directly can't dodge the limit by faking
addresses. Keeping the app behind Cloudflare (with Access and a country block if you like) is still the best outer
layer, and two-factor sign-in is the best defence if that layer is ever bypassed.

### Encryption at rest

Everything in the library folder is encrypted: the database (document details, full-text index, settings), every
document file, thumbnails, the trash, database snapshots and camera-scan photos. A stolen NAS, a pulled disk, or a copy
of the folder (Hyper Backup, cloud sync) reveals nothing, not even file names.

- **How:** one random 256-bit master key. The database uses **SQLCipher 4**: each page is encrypted with AES-256 and
  authenticated with HMAC-SHA512. Files use **AES-256-GCM** in 64 KiB authenticated chunks, with a fresh key for
  every file, so any tampering or truncation is detected. File names on disk are a keyed hash (`files/3f9c…`).
  The master key is stored only wrapped by your password, using **Argon2id** (64 MiB, 3 passes), in `vault.json`.
- **After a restart the library is locked** until you sign in. Until then nothing is imported, and scans wait in the
  inbox. The sign-in page says when this is the case. (If you set `DM_PASSWORD`, the library unlocks itself at start,
  but then anyone who can read your compose file can unlock it.)
- **Recovery key:** when the library is first encrypted, you're shown a recovery key (14 groups of 4 characters). Save
  it in a password manager or on paper, **not** on the NAS. It's the only way back in if you forget the password,
  and it also works if `vault.json` is lost. You can show it again in ⚙ Settings → Sign-in → **Show recovery key**.
  Without the password or the recovery key, **nobody can recover your documents**.
- **Existing libraries** are encrypted automatically, once, the first time you sign in after updating. A progress page
  is shown while it runs. If it's interrupted, it continues at the next sign-in. Copies made before that (Hyper Backup
  versions, Synology snapshots of the shared folder) still hold the unencrypted files: delete them once you have a
  new encrypted backup if that matters to you.
- **Getting your files out:** `docker exec -it document-manager python -m app.export /data/export` writes a decrypted
  copy (documents under their readable names, plus an unencrypted `documents.db`). Delete it when you're done.
- Not covered: the scanner inbox (the scanner writes plain files there; they're removed as soon as they're imported),
  data in memory while the app runs, and anything sent to the AI fallback. `DM_AUTH=off` means no encryption.
- **Command-line tools** (`app.backup`, `app.export`) ask for the password; run them with `docker exec -it`, or pass
  `-e DM_PASSWORD=…` or `-e DM_RECOVERY_KEY=…`.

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
   (uncheck "Rename file" to keep the name). This is the name you see in the app and get when you download the
   document. On disk the file is encrypted under a hidden name (see [Encryption at rest](#encryption-at-rest)).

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

## Folders

The sidebar lists folders under **All documents**: choosing one shows only its documents, and search, **Needs
review**, **Trash** and the other filters work within it. **All documents** lists only documents that aren't in a
folder, so filing a document takes it off that list. A search typed in **All documents** still looks in every folder
(those results show the folder's name), and **Needs review** and **Trash** cover every folder too.
- **+ New folder** makes a folder in the app. Each folder's **⋯** menu can **Rename** or **Delete** it; deleting a
  folder keeps its documents (they go back to All documents).
- **Drag and drop** (on a computer): drag a document from the list onto a folder to move it there, onto **+ New
  folder** to make one and move it in, or onto **Trash** (the message has **Undo**). In select mode, dragging a
  ticked document takes all the ticked ones. Dropping documents on **All documents** takes them out of their folder.
  On phones, use **Select → Move to folder**.
- Files added while a folder is open (the Add button or dropped on the page) go into that folder.
- A **watch folder** (below) fills the folder of the same name with what's saved to its NAS folder. Watching a share
  as "Work" therefore fills an existing "Work" folder. A watched folder is deleted by removing it in Settings.

## More watch folders (shares), each with its own view

Besides the scanner inbox, the app can watch other folders, for example a `Work` share on the NAS. Each one gets its
own entry in the sidebar, under **All documents**: choosing **Work** shows only what was saved to that folder, and
search, **Needs review**, **Trash** and the other filters work within it. Its documents aren't listed in **All
documents**, but a search there finds them.
- **Mount the NAS once,** at `/nas`: the Synology compose file does this with `- /volume1:/nas`. After that, folders
  are added, changed and removed in **Settings → More watch folders** only, with no compose changes or restarts:
  **Add folder…** opens the NAS, where you pick a shared folder or a folder inside one (or make a **New folder**). The
  scanner inbox has a **Browse…** button too. The app can only open what the container's user (`user:` in the
  compose file) may open on the NAS. To expose less, mount a narrower folder at `/nas` instead.
- **The library is protected:** the picker greys out the library's own folder and anything containing it, and the app
  refuses any watch folder that is (or is inside, or contains) the library or the inbox. This compares the actual
  folders, so `/nas/docker/document-manager/data` is recognized as the library even though the app calls it `/data`.
- **Works like the inbox:** files are imported once they stop changing and then removed, each folder gets its own
  `Import as-is/` and `Failed/` subfolders, and subfolders are imported too. If a folder goes missing, Settings shows
  **Folder missing** and the other folders keep working.
- A document's details show which folder it came from. Renaming a folder in Settings takes its documents along. A
  file that's already in the library joins the folder it's saved to, unless it's already in another one. Removing a
  folder from Settings stops watching it; its documents keep their view until they're deleted.
- Folders mounted one by one under `/shares` (as in 2.8–2.9) keep working, and can be browsed too.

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

## Installing it as an app (Android, iPhone, desktop)

Document Manager can be installed like an app: its own icon, full screen without the browser bar, and its own
entry in the app switcher. It's still the same app on your server, so it's always up to date. Installing needs your
**HTTPS** address (e.g. through Cloudflare).

- **Android (Chrome, Edge, Samsung Internet):** open the app, then **⋮ → Install app** (or **Add to Home screen**).
  Long-press the icon for a **Scan** shortcut straight to the camera.
- **iPhone / iPad (Safari):** **Share → Add to Home Screen**.
- **Desktop (Chrome, Edge):** the install icon at the right of the address bar.

### Share to Document Manager (Android)

Once installed on Android, **Documents** appears in the Android share sheet. Share PDFs or pictures from Gmail,
Files, Photos, WhatsApp or any other app, and they're added and read just like **Add documents**.
- If you're signed out, or the library is locked after a restart, the files wait on the phone. Sign in and they're
  uploaded, then deleted from the phone's browser storage.
- Anything that isn't a PDF or picture is skipped, with a message.
- iPhone and iPad don't let installed web apps receive shares. Use **Add documents** there.

The installed app also shows a "Can't reach Document Manager" page with **Try again** when the server can't be
reached. Nothing else is stored on the phone: documents always come from the server.

## Deleting and the trash

Deleting a document moves it to the **Trash** (sidebar), and the message that appears has an **Undo** button.
In the trash you can **Restore** a document, with its details, or **Delete forever**. **Empty trash** clears it at once.
Documents are removed for good 30 days after they were deleted (`DM_TRASH_DAYS`). Adding a file that's in the trash again
brings it back. Trashed files live in the library's `trash/` folder, so backups include them.

## Changing several documents at once

Press **Select** above the results, then tick documents (click or tap them; Shift-click selects a range). The bar
at the bottom can **add or remove tags**, **set the type** or **sender** (files are renamed to match, except as-is
imports), **move to folder** (which watch folder's sidebar view they're listed under), **re-analyze**, or **move to the trash**. In the trash it can **restore** or **delete forever**. The box
in the bar ticks every loaded document, and then **Select all N** takes every match of the current search and
filters. Documents an action can't apply to (still processing, say) are skipped, and the message says why.
Changing the search clears the selection. **Done** or Esc leaves select mode.

## Searching

The **− / +** buttons above the results change the row size: **list** (one line per document, no thumbnails),
**compact**, **normal** and **large**. The browser remembers your choice.

On a **wide window** (1180 pixels or more) the open document stays beside the list: its page, its details and the list
are all in view, and a list in date order is grouped by month.
- **Select a field** (type, date, sender, amount or account) to highlight where it's written on the page. Scans take
  a few seconds the first time, because their words are read again with local OCR.
- The new **file name** shows as you edit. For a document marked **Review**, **Looks right, file it** saves it and opens
  the next one that needs a look.
- **Larger page** gives the page the full width. **Open** shows the file in the browser's own viewer, to print or
  select text.
- **✕** or Esc closes the document and gives the list the whole width; the browser remembers that. ↑ and ↓ move through
  the list and Enter opens a document.

- Full-text search (SQLite FTS5, stemmed) over title, sender, type, tags, summary, notes, the full document
  text, and the original filename. Words are prefix-matched and ANDed; use `"quotes"` for phrases.
- Filters: type, year, sender, tag, date range, amount range, "needs review".
- Press `/` to jump to the search box. Links like `/#doc=12` open a document directly.

## AI setup (optional)

Create an API key in the [Claude Console](https://platform.claude.com/settings/keys) and paste it into
⚙ Settings → AI assistance → **Anthropic API key**. The app checks it with Anthropic (a free request) before saving,
then keeps it in the encrypted database. Settings only ever shows its first and last characters, scripts with API
tokens can't change it, and the decrypted export (`python -m app.export`) leaves it out. **Remove** deletes it.

The compose files no longer have an `ANTHROPIC_API_KEY` line. If you add one yourself under `environment:`, it
still works and takes priority over Settings, which then shows it as set in the compose file. Settings is the
better place: a key in the compose file sits in plain text on the NAS, the Settings key doesn't.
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
| `DM_DATA_DIR` | `/data` | database, filed documents, thumbnails (all encrypted) |
| `DM_HOST` | `0.0.0.0` | address the app listens on. With host networking that's the host's own: `127.0.0.1` keeps it to the host (and its reverse proxy) |
| `DM_AUTH` | `on` | `off` disables sign-in entirely |
| `DM_SETUP_LAN` | `on` | first-launch setup from the home network needs no setup code; `off` always asks for it |
| `DM_PASSWORD` | *(none)* | optional: fixes the password in config instead of setting it on first launch. Changing it signs everyone out. Also unlocks the encrypted library at start |
| `DM_RECOVERY_KEY` | *(none)* | only for command-line tools (`app.backup`, `app.export`): unlocks with the recovery key. Don't put it in the compose file |
| `DM_USERNAME` | `admin` | username, used with `DM_PASSWORD` |
| `DM_SECRET_KEY` | *(random, saved as `data/session.key`)* | signs session cookies; set it only to manage the key yourself |
| `DM_PORT` | `8765` | port the app listens on (with host networking, directly on the host) |
| `DM_WATCH_DIR` | `/inbox` | default scanner inbox |
| `DM_NAS_DIR` | `/nas` | where the NAS is mounted; Settings' folder picker browses it (see *More watch folders*) |
| `DM_SHARES_DIR` | `/shares` | where watch folders were mounted one by one before 2.10; also browsable |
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
app/places.py     where on the page a detail is written (highlights in the document view)
app/analyze.py    local classification & metadata rules, filename builder
app/ai.py         Claude fallback (structured output)
app/backup.py     database snapshots + library consistency check
app/vault.py      encryption at rest: keys, recovery key, encrypted file format, hidden file names
app/migrate.py    one-time encryption of an existing library
app/lifecycle.py  locked → opening → ready: unlock at sign-in, then start background work
app/mfa.py        two-factor sign-in (authenticator app, passkeys, recovery codes) and API tokens
app/export.py     decrypted copy of the library (python -m app.export)
app/trash.py      trash: move, restore, 30-day clean-up
app/db.py         SQLite (SQLCipher) schema, FTS5 search, facets
app/static/       single-page UI (no build step); manifest.webmanifest + sw.js make it installable and a share target
tests/            end-to-end smoke test
docs/             maintenance (backup/restore) guide
synology/         Container Manager project + setup guide
Dockerfile, docker-compose.yml, .github/workflows/docker.yml
data/, inbox/     library and scanner inbox for docker compose (git-ignored)
requirements.in   Python packages the app uses directly (edit this one)
requirements.txt  lock file: every package pinned, generated by pip-compile (don't edit by hand)
CHANGELOG.md      release notes; LICENSE (MIT)
```

## Updating Python packages

The image installs exactly what `requirements.txt` lists, so builds are repeatable. Dependabot updates it weekly in
pull requests, each tested by the Docker build. To change packages by hand, edit `requirements.in`, then regenerate the lock:

```
pip install pip-tools
pip-compile --strip-extras --no-emit-index-url requirements.in
```

## Logo

The logo files are in [`docs/`](docs): `logo.svg` (for light backgrounds), `logo-dark.svg` (for dark backgrounds),
and the square app icon `app/static/logo-mark.svg` (also used as the browser tab icon and, as
`apple-touch-icon.png`, the home-screen icon). Write the name as **Document Manager by bah software**, with
"bah software" always in lowercase.

## License

MIT, © 2026 bah software. See [LICENSE](LICENSE).
