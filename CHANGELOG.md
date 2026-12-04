# Changelog

All notable changes are listed here. Versions follow [semantic versioning](https://semver.org/):
**major** = needs manual steps when updating, **minor** = new features, **patch** = fixes.

Releasing: add a section below (move items out of *Unreleased*), commit, then tag and push:
`git tag v1.2.3 && git push origin v1.2.3`. The build checks that the section exists, publishes the image
(`:1.2.3`, `:1.2`, `:1`, `:latest`) and creates a GitHub Release with the section as its notes.

## [Unreleased]

## [1.4.0] - 2026-12-04

### Added
- **Trash:** deleting a document moves it to the Trash, with an **Undo** button in the message. From the Trash you can
  **Restore** a document or **Delete forever**, or **Empty trash**. Documents are removed for good after 30 days
  (`DM_TRASH_DAYS`). Adding a file that's in the trash brings it back.

### Fixed
- The image build: `opentelemetry-api` 1.46 (released 2026-12-04) breaks FastAPI's built-in telemetry, so every
  request failed. It's pinned to 1.45.3.

## [1.3.0] - 2026-12-03

### Added
- **Camera scans find, straighten and crop the page.** Each photo is checked on the server (OpenCV, local). The page
  is cut out along its edges, flattened to a rectangle, and shadows and uneven light are removed.
- **Page editor:** tap a scanned page to drag its four corners (with a magnifier), rotate it, reset to the detected
  outline or the whole photo, and preview the saved result.
- **Looks:** Document (white paper, black text), Gray, Color or Photo, for all pages or one at a time.
- **Live camera view** (over HTTPS): outlines the page as you aim, and with **Auto** takes the picture by itself
  once the phone is steady. It is ready for the next page as soon as you move on. Falls back to the phone's camera
  app on plain HTTP or when camera access is blocked.

### Changed
- Docker image adds `opencv-python-headless` (about 50 MB larger).
- Camera photos are uploaded at up to 3000px (was 2400px), because cropping keeps only part of the photo.

## [1.2.0] - 2026-12-02

### Added
- **Sign-in page** instead of the browser's Basic-auth popup, with "Keep me signed in for 30 days" (otherwise the
  session ends when the browser closes, or after 12 hours). Links such as `/#scan` and `/#doc=…` still open after
  signing in.
- **Admin account created on first launch.** The setup page needs a one-time **setup code** printed in the container
  log, so a stranger who reaches the URL first can't claim the app. The password is stored only as a salted scrypt
  hash in `auth.json` in the data folder.
- **⚙ Settings → Sign-in:** change the password (signs out other devices) and sign out.
- **Password reset:** `python -m app.auth reset` in the container clears the password and prints a new setup code.
  `python -m app.auth status` shows the current state.
- Five wrong passwords or setup codes from one address lock it out for 15 minutes. Behind Cloudflare the visitor's
  real address (`CF-Connecting-IP`) is used.

### Changed
- **Sign-in is now always on.** Without `DM_PASSWORD` the app no longer runs open; it asks for an admin account on
  first visit. `DM_AUTH=off` restores the old no-login behaviour for a machine nobody else can reach.
- `DM_PASSWORD` is now optional. If set, it is the password (saved hashed at startup) and can't be changed in
  Settings. Existing setups keep working; you can then remove it from the compose file.
- Sessions are signed, HttpOnly, SameSite=Lax cookies, Secure over HTTPS (including behind Cloudflare). Changing the
  password or deleting `session.key` signs everyone out.
- Scripts can still send HTTP Basic credentials (e.g. `curl -u admin:…`); the app no longer asks browsers for them.

## [1.1.0] - 2026-12-01

### Added
- **Open** and **Delete** buttons on each row of the document list (shown on hover; always visible on touch screens).

## [1.0.0] - 2026-12-01

First release.

### Documents
- Upload PDFs and images (JPEG, PNG, HEIC, TIFF…) by drag-and-drop, file picker, folder, or the **phone camera**.
  Phone photos are combined into one PDF.
- Text extraction from PDF text layers, with local **Tesseract OCR** (English + French) for scanned pages.
- **Sideways or upside-down scans** are detected and straightened in the stored file.
- **Local rule-based analysis:** type (17 kinds), date, sender, amount, account and tags. Each file is renamed
  `YYYY-MM-DD_Sender_Type[_amount].ext` and filed by year.
- **AI fallback (optional):** Claude Opus, Sonnet or Haiku, only for hard-to-read documents (Off / Automatic / Always).
  Every call's tokens and estimated cost are tracked.
- **As-is import** for documents that were already processed: name kept, no AI.
- Duplicates are detected by content (SHA-256).

### Search
- Full-text search (SQLite FTS5) with filters for type, year, sender, tag, date range, amount and "needs review".
- Row-size buttons (− / +): list, compact, normal, large.

### Scanner inbox
- A watched folder (`/inbox`), e.g. a ScanSnap save-to folder or a NAS share, with an `Import as-is` subfolder,
  a `Failed/` folder for failed imports, and clean-up of emptied subfolders.

### Reliability and maintenance
- Stopping mid-import is safe: work resumes on restart, and interrupted inbox files are put back.
- **Backup** in Settings: scheduled daily database snapshots, "Back up now", a library check, and snapshot downloads.
  `python -m app.backup` does the same from a shell. See [docs/MAINTENANCE.md](docs/MAINTENANCE.md).

### Deployment
- Docker image for amd64 and arm64 on ghcr.io, with a Synology Container Manager guide, optional login
  (`DM_PASSWORD`), and access away from home with Tailscale.
