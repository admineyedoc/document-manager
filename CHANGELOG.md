# Changelog

All notable changes are listed here. Versions follow [semantic versioning](https://semver.org/):
**major** = needs manual steps when updating, **minor** = new features, **patch** = fixes.

Releasing: add a section below (move items out of *Unreleased*), commit, then tag and push:
`git tag v1.2.3 && git push origin v1.2.3`. The build checks that the section exists, publishes the image
(`:1.2.3`, `:1.2`, `:1`, `:latest`) and creates a GitHub Release with the section as its notes.

## [Unreleased]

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
