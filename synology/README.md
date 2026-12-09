# Running Document Manager by bah software on a Synology NAS

The NAS downloads a prebuilt image, `ghcr.io/admineyedoc/document-manager:latest`. It's published for both
Intel/AMD and ARM, so it works on any NAS that can run **Container Manager** (DSM 7.2 or newer). Check Package Center
to see whether your model has Container Manager.

## 1. Prepare folders and your user ID

1. **Create the folders.** In **File Station**, create:
   - `docker/document-manager/data`: the library (database and filed documents). Back it up as described in
     [docs/MAINTENANCE.md](../docs/MAINTENANCE.md).
   - A shared folder for scans, e.g. `Scans`. This is the scanner inbox.
2. **Find your user and group IDs.** Enable SSH (Control Panel → Terminal & SNMP), SSH in and run `id`.
   You'll see something like `uid=1026(you) gid=100(users)`. You can disable SSH again afterwards.
   The container runs as this user, so the files it creates belong to you.

## 2. Create the project

1. Open **Container Manager → Project → Create**.
2. **Name:** `document-manager`. **Path:** `/volume1/docker/document-manager`.
3. **Source:** "Create docker-compose.yml". Paste [`docker-compose.yml`](docker-compose.yml) and edit:
   - `user:` your `uid:gid` from step 1
   - the two volume paths, if yours differ
4. Click **Next**, then **Done**. Container Manager downloads the image and starts it.

The container uses **host networking** (`network_mode: host`): the app listens on the NAS's own port 8765, there's no
`ports:` line, and it sees each device's real address (used for the sign-in rate limit and the home-network setup).
If another app on the NAS already uses 8765, change `DM_PORT` in the compose file and use that port everywhere below.

Open `http://<nas-ip>:8765` from any computer or phone **on your home network**. The first time, it asks you to
create the admin account:
1. **Choose a username and password** (at least 10 characters). On your home network, that's all it asks.
2. **Setting it up from outside your home** (e.g. through Cloudflare)? Then it also asks for a **setup code**: find it
   in **Container Manager → Container → document-manager → Log**. It looks like `Setup code: ABCD-EFGH-JKMN`.

You're signed in. Change the password later in ⚙ Settings → Sign-in.

3. **Save the recovery key.** Next, the app shows your library's **recovery key**. Everything in the data folder is
   encrypted with a key that only your password, or this recovery key, can unlock. Save it in a password manager or
   print it, and keep it off the NAS. Without the password or this key, nobody can read your documents again.

**Two-factor sign-in (recommended once you reach the app from outside your home):** ⚙ Settings → Sign-in →
**Two-factor & API tokens…** Add an authenticator app, a passkey (needs your HTTPS address), or both, and save the
recovery codes.

**On your phone:** open your HTTPS address and install it as an app (Android: Chrome **⋮ → Install app**; iPhone:
Safari **Share → Add to Home Screen**). On Android, **Documents** then shows up in the share sheet, so you can send
PDFs and photos to the library from any app.

**After the NAS restarts** (or the container is updated), the library is **locked** until you sign in once. Until then,
scans wait in the Scans folder, and they're imported as soon as you sign in. To have it unlock itself instead, set
`DM_PASSWORD` in the compose file. That's less safe: anyone who can read the project's compose file can then unlock
the library.

- **Forgot the password:** open the container's terminal in Container Manager (or SSH in and run
  `sudo docker exec -it document-manager sh`), then run `python -m app.auth reset`. It signs everyone out and prints a new
  setup code; reload the app to set a new password. You'll also need your **recovery key**.
- **Already had `DM_PASSWORD` in your compose file?** Updating keeps it working: on first start the password is saved
  (hashed) in the data folder. You can then delete the `DM_USERNAME` and `DM_PASSWORD` lines from the project and rebuild it,
  so the password isn't kept in plain text. While `DM_PASSWORD` is set, the password can't be changed in Settings.

## 3. HTTPS (recommended)

Without HTTPS, the password and session cookie cross your network unencrypted.
1. **Add a reverse proxy rule.** Go to **Control Panel → Login Portal → Advanced → Reverse Proxy → Create**:
   - Source: `HTTPS`, hostname e.g. `docs.<yourname>.synology.me`, port `443`
   - Destination: `HTTP`, `localhost`, port `8765`
2. **Get a certificate.** In **Control Panel → Security → Certificate**, get a Let's Encrypt certificate for that hostname
   and assign it to the reverse-proxy entry.
3. **Close the plain-HTTP port (optional).** Once HTTPS works, add `DM_HOST: "127.0.0.1"` under `environment:` and
   rebuild the project. The app is then only reachable through the proxy.

Don't port-forward this to the internet. For access away from home, use Tailscale (next section).

## Access away from home (Tailscale)

QuickConnect can't be used: it only relays DSM and Synology's own apps, not containers. Tailscale is a private,
encrypted network between your own devices. It's free for personal use and needs no router changes.

1. **On the NAS:** install **Tailscale** from Package Center, open it, and sign in. Choose an account you'll also use on your phone.
2. **On your phone and laptop:** install the Tailscale app and sign in with the same account.
3. **Open the app:** use `http://<nas-name>:8765`. The NAS name is shown in the Tailscale app or at
   [login.tailscale.com/admin/machines](https://login.tailscale.com/admin/machines). The NAS's `100.x.y.z` Tailscale address works too.
   Add it to your phone's Home Screen; `http://<nas-name>:8765/#scan` opens the camera directly.

Notes:
- **The address works at home too,** as long as Tailscale is on, so one bookmark covers both.
- **Plain `http://` is fine here:** Tailscale encrypts the connection end to end, password included.
- **Keep port 8765 open on the network:** if you set `DM_HOST: "127.0.0.1"` (step 3 of HTTPS), Tailscale can't reach
  the app. Remove that line, or reach the app at home through the reverse proxy and on Tailscale through `:8765`.
- **Turn off key expiry for the NAS:** in the Tailscale admin console, choose the NAS → **Disable key expiry**. Otherwise it
  drops off your network every few months until you sign in again.

## 4. Point the scanner at the inbox

- **ScanSnap Home on a computer:** connect to the NAS share first (macOS: Finder → Go → Connect to Server →
  `smb://<nas-ip>/Scans`). Then set your ScanSnap Home profile's **Save to** folder to that share.
- **ScanSnap models that save directly to a network folder:** if your model supports this, point it at the `Scans` share.
- **Already-processed files:** drop them in `Scans/Import as-is/`. They keep their names and skip analysis and AI.

Scans pile up safely while the container is stopped and are imported when it starts. Stopping or restarting the
container mid-import is also safe: unfinished documents resume where they left off.

Subfolders inside `Scans` are scanned too. Once their files are imported, empty subfolders are removed after a
minute's delay, so a scanner that has just created a folder isn't disturbed. A folder that still contains anything else, e.g. a `.txt` file, is left
alone. Synology's own folders (`@eaDir` thumbnails, `#recycle`) and hidden folders are never imported or removed.

## 5. More watch folders (optional)

The compose file mounts the NAS once (`- /volume1:/nas`), so other shares are added from the app, with no compose
changes: in ⚙ **Settings → More watch folders**, press **Add folder…**, open a share (or make a **New folder**), and
press **Choose this folder**. Each one gets its own view in the sidebar, e.g. **Work** under **All documents**.
- The app can open only the shares the NAS user from `user:` may open, so give that user read/write access to each
  share it should watch (**Control Panel → Shared Folder → Edit → Permissions**). A share it can't open says so in
  the picker.
- Installed before 2.10? Add the `- /volume1:/nas` line under `volumes:` in the project's compose file once, then
  **Build**. Shares you mounted one by one under `/shares` keep working.

## Updating

`:latest` is the newest **release**. Releases are listed, with what changed, on the project's GitHub **Releases** page and in
[CHANGELOG.md](../CHANGELOG.md). The installed version is shown at the bottom of ⚙ Settings. To update:
- **Container Manager:** **Project → document-manager → Stop**, then **Image → ghcr.io/admineyedoc/document-manager →
  Update** (or delete the image and pull it again), then start the project.
  Menu names vary a little between DSM versions.
- **Over SSH:** `cd /volume1/docker/document-manager && sudo docker compose pull && sudo docker compose up -d`

Your library lives in the data folder and survives updates. Press **Back up now** in ⚙ Settings → Backup first.
After an update, sign in once to unlock the library.

**Updating from a version without encryption:** the first sign-in after the update encrypts the library. A progress page
shows while it runs, which takes about a minute per few hundred documents. Then you're shown the recovery key to save.
Older Hyper Backup versions and Btrfs snapshots of the shared folder still hold the unencrypted files. Once a new
backup has run, you can delete the old versions if that matters to you.

**Choosing the image tag:**
- **`:latest`:** recommended; always the newest release.
- **`:1`:** stays on 1.x. A 2.0 release may need manual steps, so you choose when to switch.
- **`:1.0.0`:** pinned to one release. To roll back after a bad update, set the previous version in the compose `image:`
  line and rebuild the project. You can't roll back to a version from before encryption (it can't read the encrypted
  library), unless you also restore the data folder from a backup made before the update.


## Going back to an older version

Change the image in the compose file from `:latest` to a version, e.g. `ghcr.io/admineyedoc/document-manager:2.11.0`,
and **Build**. Press **Back up now** (⚙ Settings → Backup) first.
- **Any 2.x version** works with the library; newer features (e.g. folders, before 2.8.0) are just missing until
  you update again. Nothing is lost: what newer versions added stays in the library for when you come back.
- **1.x versions** can't read an encrypted library: the container stops at start ("file is not a database"), without
  changing anything. Put a 2.x image back.
- From 2.13.0 on, a library records the oldest version that can still use it safely. If a future version ever changes
  the library in a way older versions would get wrong, those older versions say so and don't open it, instead of
  misreading it. Install the newer version again, or restore a backup made with the older one.

## Performance

OCR runs on the NAS CPU. Expect a few seconds per scanned page on a Celeron/Atom, and faster on Ryzen models.
`DM_WORKERS: "1"` keeps the NAS responsive. Documents with a text layer, e.g. searchable PDFs from ScanSnap,
skip OCR and are nearly instant.

## Troubleshooting

- **The container stops right after starting, or the log says "Cannot write to /data":** the `user:` IDs can't write to the
  data folder. A frequent cause is the **group**: Synology folders are often owned by `administrators` (gid 101) rather than
  `users` (gid 100). The log shows the folder's owner and group and suggests the exact `user:` line. Check yourself with
  `ls -lnd /volume1/docker/document-manager/data`, which shows the owner and group numbers. Alternatively, give your user Read/Write
  on the shared folder.
- **"Cannot write to /inbox" warning:** same fix for the Scans folder. The library keeps working meanwhile; only automatic
  imports stop.
- **Nothing gets imported:** after a NAS restart the library stays locked until you sign in. Open the app and sign in.
  Otherwise, in ⚙ Settings, check that the scanner inbox shows `/inbox`. That's the path inside the container.
- **"Your password is right, but it doesn't open the library's encryption key":** the password was changed outside the
  app (in `DM_PASSWORD`), or `vault.json` is missing from the data folder. Enter your recovery key on the sign-in page once.
- **Logs:** Container Manager → Container → document-manager → Log.
