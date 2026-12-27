# Changelog

All notable changes are listed here. Versions follow [semantic versioning](https://semver.org/):
**major** = needs manual steps when updating, **minor** = new features, **patch** = fixes.

Releasing: add a section below (move items out of *Unreleased*), commit, then tag and push:
`git tag v1.2.3 && git push origin v1.2.3`. The build checks that the section exists, publishes the image
(`:1.2.3`, `:1.2`, `:1`, `:latest`) and creates a GitHub Release with the section as its notes.

## [Unreleased]

## [2.14.1] - 2026-12-26

### Changed
- **Calmer, more even look.** The area behind an open document is neutral grey instead of blue, the list's buttons share
  one height, spacing and corners follow one scale, and symbols in the text are now icons.
- AI, OCR, as-is and folder badges are grey, so **Review** and errors stand out.
- The date range filter shows whole dates, on two lines.

### Fixed
- Buttons in the dark theme, and badges, selected filters and small text in the light theme, are easier to read.
- The closed document panel no longer casts a grey shadow along the right edge of the screen on phones.
- The **Show** button on the sign-in and setup pages is inside the password field again.

## [2.14.0] - 2026-12-24

### Added
- **The document opens beside the list on wide windows** (1180 pixels or more), instead of over it. The first document
  opens by itself; ✕ or Esc gives the list the whole width, and the browser remembers that. Phones and smaller windows
  work as before.
- **See where a detail was read.** On a wide window, selecting the type, date, sender, amount or account highlights it on
  the page. It works without AI, for text PDFs and (after a few seconds of local OCR) scans.
- **Looks right, file it** saves a document marked Review and, on a wide window, opens the next one. The message says why
  it needs a look.
- The new file name shows while you edit the details. The list is grouped by month when it's in date order, and
  works from the keyboard (↑, ↓, Enter).
- **Scan** has its own button on computers too.

### Changed
- Leaving a document with unsaved changes asks first, and saving sends only the fields you changed.
- **Scans are read faster on busy servers.** Tesseract now uses one thread per page, because documents are already read in
  parallel. Set `OMP_THREAD_LIMIT` to change it.

## [2.13.4] - 2026-12-09

### Changed
- **AI cost is no longer on the main screen** ([#4](https://github.com/admineyedoc/document-manager/issues/4)). The sidebar
  shows just the document count; AI usage and estimated cost are under **Settings → AI usage**.

## [2.13.3] - 2026-12-09

### Changed
- **Updated Python packages:** anthropic 2.17.0, FastAPI 0.165.2, and opentelemetry-api allowed up to 1.46.x.

## [2.13.2] - 2026-12-09

### Fixed
- **The list keeps its place after a change.** After *Load more*, moving, tagging or deleting a document further down
  (or new documents arriving) reloaded only the first 50 and jumped back to the top. The list now reloads as many as
  were shown and stays where it was. Changing the search, a filter or the view still starts at the top.

## [2.13.1] - 2026-12-09

### Fixed
- **Select: ticking a document's checkbox now shows the tick.** Clicking the checkbox itself picked the document but
  the tick vanished, so ticking it again un-picked it, and *Move to folder* (and the other selection actions) then
  left those documents out. Clicking elsewhere on the card already worked.

## [2.13.0] - 2026-12-09

### Changed
- **All documents lists only documents that aren't in a folder.** Moving a document into a folder (or saving it to a
  watched folder) takes it off the All documents list; it's under its folder in the sidebar. A search typed in All
  documents still looks in every folder, and those results show the folder's name. Needs review and Trash still cover
  every folder. Dropping documents on **All documents** takes them out of their folder, and deleting a folder puts
  its documents back in All documents. If every document is in a folder, All documents says so instead of looking
  empty.

### Added
- **Downgrade guard.** The library now records the oldest version that can still use it safely. If a future version
  changes the library in a way older versions would get wrong, an older version shows a clear message (Install the
  newer version again, or restore a backup) and doesn't open it, instead of misreading or damaging it. Changes that
  older versions simply ignore, like every change so far, don't block going back: any 2.x version still works with a
  library this version has used. See *Going back to an older version* in synology/README.md.

## [2.12.0] - 2026-12-09

### Added
- **Make your own folders.** **+ New folder** in the sidebar makes a folder in the app, without a NAS share. Each
  folder's **⋯** menu renames or deletes it (its documents stay in All documents). A watch folder with the same name
  fills it with what's saved to its share.
- **Drag and drop** on a computer: drag documents from the list onto a folder in the sidebar to move them, onto
  **+ New folder**, or onto **Trash** (with **Undo**). In select mode, all the ticked documents go together.
- Files added while a folder is open go into that folder. **Move to folder** also offers **New folder…**.

## [2.11.0] - 2026-12-09

### Added
- **Move to folder** for selected documents: **Select**, tick documents, then **Move to folder** lists them under
  another watch folder's view in the sidebar, or under none (**All documents** only). Their files stay where they are
  in the library. The button appears once at least one watch folder is set up.

## [2.10.0] - 2026-12-09

### Changed
- **Watch folders are set up in the app only.** Mount the NAS once (`- /volume1:/nas`, now in the Synology compose
  file) and add, change or remove watch folders in **Settings → More watch folders** without touching the compose
  file or restarting: **Add folder…** opens a folder browser of the NAS, with **New folder**. The scanner inbox has a
  **Browse…** button too. **Updating:** add the `- /volume1:/nas` line under `volumes:` once and rebuild. Folders
  mounted one by one under `/shares` keep working.
- The library can't be picked as a watch folder by another name: every overlap check (library, inbox, other folders)
  now compares the folders on disk, so `/nas/docker/document-manager/data` is recognized as the library (`/data`)
  and `/nas/Scans` as the inbox (`/inbox`). The folder browser greys out the library.

## [2.9.0] - 2026-12-09

### Changed
- **Watch folders get their own view in the sidebar instead of a tag.** Each folder from Settings → More watch
  folders is listed under **All documents**, with its count; choosing it shows only what was saved there, and search,
  Needs review, Trash and the other filters work within it. Folders no longer have tags. Documents already tagged
  by a folder in 2.8.0 keep those tags; remove them with **Select → Remove tag** if you like. Renaming a folder in
  Settings takes its documents along, and a file that's already in the library joins the folder it's saved to.

## [2.8.0] - 2026-12-09

### Added
- **More watch folders, each with its own tags.** Besides the scanner inbox, the app can watch other folders, e.g. a
  `Work` share, and tag everything saved there (e.g. `corporate`). Set them up in **Settings → More watch folders**
  after mounting each share under `/shares` (see the compose files). Folder tags are kept when a document is
  re-analyzed, and its details show which folder it came from. A missing share is reported in Settings without
  stopping the other folders.
- **Select several documents and change them together.** **Select** above the results adds tick boxes (Shift-click
  for a range, or select every match of the current search). Then add or remove tags, set the type or sender,
  re-analyze, or move to the trash, or in the trash restore or delete forever. Documents an action can't apply to
  are skipped, with the reason.

### Changed
- Settings stays open until it's saved, so a rejected value (e.g. a folder that doesn't exist) can be fixed without
  typing everything again.
- The first start after updating rebuilds the documents table once more, to add
  the new fields without slowing search down. On a NAS this can take up to a minute for a large library.

## [2.7.2] - 2026-12-09

### Fixed
- **PDF previews on phones.** Android Chrome blocked the preview ("This content is blocked") and iPhones showed
  only the first page, because phone browsers can't show a PDF inside a page. On phones and tablets the preview
  now shows every page as an image, drawn on the NAS at the screen's resolution and loaded as you scroll.
  Computers keep the browser's PDF viewer. Open and Download still give the original file.

## [2.7.1] - 2026-12-09

### Fixed
- **The top bar stays visible while scrolling** on computers and phones, so search, scan and Add are always in
  reach. It was meant to, but scrolled away after the first screen. The filter sidebar on computers now also
  stays in place, just below the top bar.
- **Search is much faster and no longer freezes the app.** On a 5,000-document encrypted test library a search
  for "invoice" went from about 2 seconds to 50 ms, and a 1–2 letter search-as-you-type prefix from about
  36 seconds to under 0.1 second. Changes:
  - Result snippets are made only for the page of results shown, not for every match before sorting.
  - The database keeps each document's long text after its other fields, so filters and lists no longer read
    (and decrypt) the full text of every document. The full-text index gains a prefix index for
    search-as-you-type, and status changes no longer re-index a document's text.
  - Searches, lists and counts use their own read connections, so they no longer wait behind each other, imports
    or edits.
  - The browser cancels a search when a newer one replaces it.
  - The first start after updating upgrades the database once, during "Opening the library". It takes a few
    seconds for a large library.

## [2.7.0] - 2026-12-07

### Changed
- **Host networking.** Both compose files now use `network_mode: host` instead of publishing a port. The app listens
  on the NAS's own port 8765 (`DM_PORT` changes it) and sees each device's real address, so the sign-in rate limit
  and the home-network setup check work per device. **Updating on Synology:** paste the new
  `synology/docker-compose.yml` (or replace the `ports:` lines with `network_mode: host`) and rebuild the project.
  To keep the app reachable only through the DSM reverse proxy, set `DM_HOST: "127.0.0.1"` instead of the old
  `127.0.0.1:8765:8765` port mapping. The local `docker-compose.yml` keeps the app on `127.0.0.1` by default.
- The container health check follows `DM_PORT`.
- `/healthz` treats any proxy header as "not local", since with host networking DSM's reverse proxy also connects
  from the loopback address.

## [2.6.0] - 2026-12-06

### Added
- **Add the Anthropic API key in Settings** (⚙ Settings → AI assistance → Anthropic API key), no compose file or
  restart needed. The key is checked with Anthropic before it's saved, kept in the encrypted database, shown only as
  `sk-ant-…abcd`, can't be changed with API tokens, and is left out of the decrypted export. `ANTHROPIC_API_KEY` in
  the compose file still works and takes priority.

### Changed
- The `ANTHROPIC_API_KEY` line is gone from both compose files (`docker-compose.yml`, `synology/docker-compose.yml`):
  add the key in Settings instead. **If your NAS compose file still has the line with a key in it, paste the key
  into Settings, then delete the line**, so the key isn't kept in plain text. An empty `ANTHROPIC_API_KEY: ""` line
  does no harm, but can go too.

## [2.5.0] - 2026-12-06

### Changed
- **First-launch setup from your home network needs no setup code.** Open the app from any computer or phone on
  the same network as the NAS and just choose a username and password. Setup from outside (e.g. through
  Cloudflare) still needs the code from the container log. `DM_SETUP_LAN=off` always asks for it.

### Fixed
- **The authenticator QR code wouldn't scan.** The page cropped its right and bottom edges, including one of the
  corner markers scanners need. It's now scaled to fit, with the standard white margin around it.

## [2.4.1] - 2026-12-06

### Security
- **The version is no longer shown before sign-in.** `/healthz` now tells outsiders only `{"ok":true}` (the version
  and state are still shown inside the container and to a signed-in browser). Page asset links no longer contain
  the version, and the server no longer names its software in a `server:` header.
- **Sign-in rate limit can't be dodged by faking addresses.** Forwarding headers are believed only from a proxy on
  a private network (cloudflared, DSM's reverse proxy), and the proxy's own `X-Forwarded-For` entry is used.
- **Security headers on every response:** a strict Content-Security-Policy (only the app's own scripts can run),
  `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: same-origin`.
- **Big requests before sign-in are refused** (sign-in and setup take at most 64 KB), and `/share` checks the
  sign-in before reading any upload.

### Fixed
- Sharing to the installed app ignored the files in the rare case the browser sent them straight to the server
  instead of through the app's service worker.

## [2.4.0] - 2026-12-06

### Added
- **Install it as an app.** On Android, **⋮ → Install app** in Chrome gives Document Manager its own icon, a full-screen
  window and a **Scan** shortcut (long-press the icon). It also installs on desktop Chrome/Edge, and the iPhone
  home-screen icon is unchanged. Needs the HTTPS address.
- **Share to Document Manager (Android).** The installed app appears in the share sheet: share PDFs or pictures from
  any app and they're added like **Add documents**. If you have to sign in or unlock first, the files wait on the
  phone and upload afterwards.
- A "Can't reach Document Manager" page in the installed app when the server is offline.

## [2.3.0] - 2026-12-06

### Added
- **New logo.** The official name is now **Document Manager by bah software**. The app header, sign-in, setup and
  recovery-key pages show the new logo with "by bah software", and so do the browser tab icon, a new home-screen icon
  for iPhone and iPad, the README, and the container image's title and vendor labels.

### Changed
- The MIT license is now held by **bah software**.

## [2.2.1] - 2026-12-06

### Fixed
- **Two-factor & API tokens…** in Settings did nothing for some people. The dialog now opens straight away, and any
  problem loading it shows inside the dialog. Error messages also show above open dialogs instead of behind them.
- After an update, browsers and proxies such as Cloudflare always load the new app files: pages now link them as
  `app.js?v=<version>`.

## [2.2.0] - 2026-12-06

### Added
- **Two-factor sign-in** (⚙ Settings → Sign-in → Two-factor & API tokens). Use an **authenticator app** (TOTP, set
  up with a QR code), **passkeys or security keys** (Face ID, Touch ID, Windows Hello, YubiKey), or both. You also get
  10 one-time **recovery codes**. Turning it on signs out other browsers, and every change asks for the password.
  `python -m app.auth disable-2fa` turns it off if the phone and codes are lost.
- **API tokens** for scripts. With two-factor sign-in on, the password alone (HTTP Basic) is refused. Named,
  revocable tokens (`Authorization: Bearer dmt_…`) take its place. They can also unlock the encrypted library after a
  restart, but can't change sign-in settings or read the recovery key.

### Changed
- Existing sessions are signed out once by this update (the session format changed).

## [2.1.1] - 2026-12-06

### Fixed
- The Settings dialog and the rest of the app are never cached, by the browser or by a proxy such as Cloudflare
  (`Cache-Control: no-store`), so settings always show their current values.

## [2.1.0] - 2026-12-06

### Added
- **⚙ Settings → Document list:** choose what each document in the list shows: thumbnail, type, sender, document
  date, date added (new, off by default), pages, summary/search excerpt, tags, amount, and the AI, OCR, As-is and
  Review badges. Saved on the server, so it applies on every device. Status badges (queued, error, trash) always show.

## [2.0.0] - 2026-12-06

Major version: once the library is encrypted, you can't roll back to 1.x (it can't read the encrypted library)
unless you also restore a backup made before updating. After updating, **sign in once**: the library is encrypted,
and you're shown a **recovery key to save**. From now on the library is locked after each restart until someone
signs in (or `DM_PASSWORD` is set).

### Added
- **Encryption at rest.** Everything in the library folder is now encrypted: the database, document files,
  thumbnails, trash, database snapshots and camera-scan photos. File names on disk are hidden too.
  - The database uses SQLCipher 4 (AES-256 with HMAC-SHA512 on every page). Files use AES-256-GCM in authenticated
    64 KiB chunks, with a fresh key for each file. A random 256-bit master key is stored only wrapped by the admin
    password, using Argon2id.
  - **The library is locked after every restart** until someone signs in. Scans wait in the inbox until then.
    `DM_PASSWORD` unlocks it automatically at start.
  - A **recovery key** is shown once when the library is encrypted, and again in ⚙ Settings → Sign-in → Show recovery
    key. Setting a new password after `python -m app.auth reset` needs it. It also opens the library if `vault.json`
    is lost.
  - **Existing libraries are encrypted automatically** at the first sign-in after updating, with a progress page. It's
    safe to interrupt; it continues at the next sign-in.
  - `python -m app.export <folder>` writes a decrypted copy of the library. `python -m app.backup reimport` puts files
    the database doesn't know back into the inbox. The command-line tools ask for the password, or take
    `DM_PASSWORD` or `DM_RECOVERY_KEY`.
  - `DM_AUTH=off` now also means no encryption, and an encrypted library won't start with it.
- Interrupted file moves (renaming, trash, restore) are now always finished at the next start.

### Changed
- Uploads and scanner-inbox files are no longer copied unencrypted into the library folder: they're read into memory,
  stored encrypted, and only then removed from the inbox. If the server stops in between, the file is still in the
  inbox and is imported again.
- Log lines no longer include document file names (container logs aren't encrypted).
- You can't roll back to an earlier version once the library is encrypted, unless you restore a backup from before.
- **Locked dependencies:** `requirements.txt` is now a lock file that pins every package, including sub-dependencies,
  generated from `requirements.in` by pip-compile. Every build installs exactly the same packages, and Dependabot
  proposes updates as tested pull requests. A new package release can no longer break a build overnight.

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
