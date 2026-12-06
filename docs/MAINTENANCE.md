# Document Manager by bah software · Maintenance: backup and restore

Everything Document Manager knows lives in **one folder**, the library (`/data` in the container):

| In the library | What it is | |
|---|---|---|
| `documents.db` (+ `-wal`, `-shm`) | the database: details, search text, AI usage (encrypted) | essential |
| `files/…` | your documents, encrypted under hidden names | essential |
| `vault.json` | the encryption key, locked with your password | essential (the recovery key can replace it) |
| `thumbs/` | preview images (encrypted) | small; back up with the rest |
| `trash/`, `incoming/` | deleted documents; documents still being processed | back up with the rest |
| `backups/` | database snapshots made by `python -m app.backup` (encrypted) | see below |

Everything is encrypted (see the README's "Encryption at rest"). A backup is only useful together with your
**password or recovery key**. Keep the recovery key somewhere other than the NAS and its backups.

The scanner inbox (`Scans`) doesn't need backing up: files only pass through it. Only `Scans/Failed/` might hold
something you want to keep.

On a Synology the library is `/volume1/docker/document-manager/data`. With the plain compose file it's `./data`.

## Database snapshots (⚙ Settings → Backup)

The database is SQLite, and a file-level copy taken **while the app is writing** can come out inconsistent. So the app
makes its own consistent, integrity-checked copies of the database into `backups/`, and your regular backup then always
includes a good one.

In **⚙ Settings → Backup**:
- **Daily database snapshot:** on by default, at **02:00**, keeping the newest **7**. The time is in your browser's time
  zone, which is saved along with it. Until you first press Save in Settings, the schedule runs on UTC. If the server
  was off at that time, the snapshot runs as soon as it's back.
- **Back up now:** takes a snapshot immediately, e.g. before an update.
- **Check library:** runs the health check (see "After any restore").
- **Snapshots:** lists the copies, each with a **Download** link. Download one now and then to keep a copy off the server.

Snapshots contain all document details and search text, but **not the document files**. Back up the whole library
folder as well (below).

The same commands work from a shell. They ask for the password, so use `-it`. Runs show up in Settings too:
```
docker exec -it document-manager python -m app.backup              # snapshot now
docker exec -it document-manager python -m app.backup --keep 14    # snapshot, keeping 14 (0 = keep all)
docker exec -it document-manager python -m app.backup check        # health check
docker exec -it document-manager python -m app.backup reimport     # add back files the database doesn't know
```
Over SSH on a Synology, put `sudo` in front. For unattended runs (a scheduled task), add `-e DM_PASSWORD=…` instead of
`-it`. The daily snapshot in Settings needs neither.

## Backup on a Synology

1. **Snapshots:** check that **⚙ Settings → Backup → Daily database snapshot** is on. Leave it at 02:00, or any time
   before your Hyper Backup runs.
2. **Hyper Backup.** Back up the whole **`docker/document-manager`** folder daily, after the snapshot, e.g. at **03:00**.
   It contains the library and the project's `docker-compose.yml`. Use a destination that isn't this NAS:
   a USB disk, another NAS or a cloud target.
   - **Turn on client-side encryption** anyway. The library is already encrypted, but `docker-compose.yml` holds your
     Anthropic API key (and `DM_PASSWORD`, if you set it). The data folder also holds `auth.json` (the hashed sign-in
     password), `vault.json` (the encryption key, locked with the password) and `session.key` (which signs sessions);
     restoring them restores your sign-in.
   - Keep several versions with Hyper Backup's rotation, e.g. "Smart Recycle".
3. **Test a restore now and then.** Restore the whole `data` folder to another place, then check that you can read it:
   `docker exec -it document-manager sh -c 'DM_DATA_DIR=/path/to/restored/data python -m app.export /tmp/test'`
   (the restored folder must be mounted in the container), or simply restore into a second test container.

## Backup with plain Docker Compose

Keep the daily snapshot on in Settings. Then back up the `data/` folder and your `docker-compose.yml`/`.env`, after the
snapshot time, with any tool (restic, borg, rsync, a cloud sync). Example crontab entry:

```
0 3 * * *  restic backup /srv/document-manager
```

The simplest fully-consistent alternative is to stop briefly: `docker compose stop`, copy `data/`, `docker compose start`.

## Restore

### The whole library: disk failure, new NAS, or moving to another server

1. Stop the container. In Container Manager: **Project → document-manager → Stop**.
2. Restore the `docker/document-manager` folder from Hyper Backup, to its original location.
   On another server, copy `data/` and the compose file there.
3. **Use the snapshot database** if the restored `documents.db` may have been copied mid-write, or if the app won't start.
   See "Only the database" below, steps 2–4.
4. Check ownership: the folder must be writable by the `user:` in the compose file.
   ```
   sudo chown -R 1026:100 /volume1/docker/document-manager/data     # your uid:gid
   ```
5. Start the project. Then run the check (see "After any restore").

### Only the database: damaged, or the app won't start

1. Stop the container.
2. In the library folder, move **`documents.db`, `documents.db-wal` and `documents.db-shm`** out of the way, e.g. into
   a `broken/` folder. **Never leave an old `-wal` or `-shm` file next to a restored database.** SQLite would apply
   it to the restored copy and damage it.
3. Copy the newest `backups/documents-<date>.db` to `documents.db`. If the library folder itself is lost, use a
   snapshot from your Hyper Backup, or one you downloaded from Settings. Snapshots are encrypted with the same key
   as the library, so they work as they are.
4. Start the container, sign in, and run the check.

Documents added after that snapshot still have their files in `files/`, but the restored database doesn't know them.
The check lists them; `python -m app.backup reimport` puts them back in the inbox and they're imported again.

### One document deleted by mistake

First look in the app's **Trash** (sidebar). Deleted documents stay there for 30 days (`DM_TRASH_DAYS`), and
**Restore** puts the document back with all its details. Right after deleting, the **Undo** button in the message
does the same.

If it's no longer in the trash (emptied, or older than 30 days), get it from a backup. File names on disk are hidden,
so restore the whole library from before the deletion and export it:
1. In Hyper Backup, restore the `data` folder from before the deletion to a **different** folder, e.g.
   `docker/document-manager/restore`, and make it visible in the container (add a volume such as
   `/volume1/docker/document-manager/restore:/restore`, or copy it into the data folder as `data/restore`).
2. Export it: `docker exec -it document-manager sh -c 'DM_DATA_DIR=/data/restore python -m app.export /data/restore-export --no-db'`.
   It asks for the password **that was in use at the time of the backup** (or set `-e DM_RECOVERY_KEY=…`).
3. Find the document under `restore-export/files/<year>/`, drop it into **`Scans/Import as-is/`**, then delete
   `restore` and `restore-export`.

## After any restore: the check

In **⚙ Settings → Backup → Check library**, or:
```
docker exec -it document-manager python -m app.backup check
```

It runs SQLite's integrity check and compares the database with `files/`. It reports:
- **Documents whose file is missing:** restore the library folder from a backup (file names on disk are hidden, so
  single files can't be matched by name).
- **Files the database doesn't know:** for example, documents added after the snapshot you restored.
  `python -m app.backup reimport` moves them (decrypted) into the scanner inbox, and they're read and filed again.

It exits with status 0 when everything is consistent.

## Updates

Updating the image never touches the library. See [synology/README.md](../synology/README.md#updating).
Before a big update, press **Back up now** in ⚙ Settings → Backup.
