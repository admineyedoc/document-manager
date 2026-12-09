"""Opening the library: unlock the encryption key, encrypt an existing library once, then start the background work
(queue, scanner inbox, backups, trash clean-up).

phase: locked  -> waiting for the admin password (after every restart, unless DM_PASSWORD is set)
       opening -> unlocked; encrypting an existing library and/or running start-up recovery
       ready   -> working normally
       error   -> opening failed (see the log); the next sign-in tries again
"""
import logging
import threading

from . import auth, backup, config, db, migrate, processor, trash, vault, watcher

log = logging.getLogger("document-manager")

_lock = threading.Lock()
_state = {"phase": "locked", "error": None}
_services_started = False


def phase() -> str:
    return _state["phase"]


def ready() -> bool:
    return _state["phase"] == "ready"


def info() -> dict:
    out = {"phase": _state["phase"], "encrypted": vault.exists()}
    if _state["phase"] == "opening" and migrate.progress.get("step") not in ("", "done"):
        out["encrypting"] = dict(migrate.progress)
    if _state["error"]:
        out["error"] = _state["error"]
    return out


def startup():
    """Server start."""
    if not auth.enabled():
        if vault.exists():
            raise SystemExit("\nThis library is encrypted, and DM_AUTH=off turns off the sign-in that unlocks it. "
                             "Remove DM_AUTH=off.\n")
        log.warning("DM_AUTH=off: the library is NOT encrypted (the admin password is what unlocks the encryption).")
        open_library()
        return
    if config.AUTH_PASSWORD and auth.current():
        try:
            unlock(config.AUTH_PASSWORD)
        except vault.NeedRecovery:
            log.error("DM_PASSWORD doesn't unlock the library (was it changed in the compose file?). Sign in with it "
                      "in the browser and enter your recovery key once.")
        return
    if vault.exists():
        log.info("The library is encrypted and locked. Sign in to unlock it; until then nothing is imported.")
    elif auth.current():
        log.info("Sign in to encrypt the library (one-time) and open it.")


def unlock(password: str, recovery_key: str | None = None):
    """Unlock (or, the first time, create) the library's key with the admin password, then open the library.
    Raises vault.NeedRecovery when the recovery key is needed, vault.BadRecoveryKey if it's wrong."""
    with _lock:
        if not vault.unlocked():
            if recovery_key:
                vault.recover(recovery_key, password)
            elif not vault.exists():
                vault.create(password)
            elif not vault.unlock(password):
                raise vault.NeedRecovery("The password doesn't open the library's encryption key.")
    open_library()


def open_library():
    """Idempotent. Encrypting an existing library runs in the background (the UI shows progress)."""
    with _lock:
        if _state["phase"] in ("opening", "ready"):
            return
        _state.update(phase="opening", error=None)
    if vault.state() == "migrating" and config.DB_PATH.exists():
        threading.Thread(target=_open, name="dm-open", daemon=True).start()
    else:
        _open()


def _open():
    global _services_started
    try:
        migrate.run()
        db.init()
        processor.recover(watcher.settings()[1])
        trash.recover()
        processor.resume_pending()
        if not _services_started:
            _services_started = True
            watcher.start()
            backup.start()
            trash.start()
        _state["phase"] = "ready"
    except db.TooNew as e:  # expected after a downgrade: a plain message, no traceback
        log.error("Library not opened: %s", e)
        _state.update(phase="error", error=str(e))
    except Exception as e:
        log.exception("Opening the library failed")
        _state.update(phase="error", error=str(e))
