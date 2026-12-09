"""Paths and tunables. Override with environment variables."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DM_DATA_DIR", BASE_DIR / "data")).expanduser()
FILES_DIR = DATA_DIR / "files"        # renamed, filed documents (by year)
INCOMING_DIR = DATA_DIR / "incoming"  # uploads waiting to be processed
THUMBS_DIR = DATA_DIR / "thumbs"
TRASH_DIR = DATA_DIR / "trash"      # deleted documents, kept TRASH_DAYS before being removed for good
TRASH_DAYS = int(os.environ.get("DM_TRASH_DAYS", "30"))
DB_PATH = DATA_DIR / "documents.db"

# Set at image build time by CI: "1.2.3" for a release, "edge" for a main-branch build; "dev" when run from source.
VERSION = os.environ.get("DM_VERSION") or "dev"
COMMIT = (os.environ.get("DM_COMMIT") or "")[:7]

HOST = os.environ.get("DM_HOST", "127.0.0.1")  # Docker sets 0.0.0.0 (publish the port to 127.0.0.1 only)
PORT = int(os.environ.get("DM_PORT", "8765"))

# Sign-in (see app/auth.py). Normally the admin password is set on first launch, using the setup code printed
# in the log. DM_PASSWORD optionally fixes the password in config instead; DM_AUTH=off disables sign-in.
AUTH_MODE = os.environ.get("DM_AUTH", "on").strip().lower()
# First-launch setup from a browser on the home network needs no setup code (the code still protects setup from
# the internet, e.g. through Cloudflare). DM_SETUP_LAN=off always asks for the code.
SETUP_ON_LAN = os.environ.get("DM_SETUP_LAN", "on").strip().lower() not in ("off", "0", "false", "no")
AUTH_USERNAME = os.environ.get("DM_USERNAME", "admin")
AUTH_PASSWORD = os.environ.get("DM_PASSWORD") or None

# Default scanner inbox (watch folder); can be changed in Settings. Docker uses /inbox.
DEFAULT_WATCH_DIR = os.environ.get("DM_WATCH_DIR", str(BASE_DIR / "inbox"))  # Docker: /inbox
# The NAS volume, mounted once (e.g. /volume1:/nas): Settings browses it to pick the scanner inbox and watch folders.
NAS_DIR = Path(os.environ.get("DM_NAS_DIR", "/nas"))
# Where watch folders were mounted one by one before 2.10 (e.g. /volume1/Work:/shares/Work); still browsable.
SHARES_DIR = Path(os.environ.get("DM_SHARES_DIR", "/shares"))

# Default AI settings (editable at runtime from the Settings dialog)
DEFAULT_AI_MODE = os.environ.get("DM_AI_MODE", "auto")  # off | auto | always
DEFAULT_AI_MODEL = os.environ.get("DM_AI_MODEL", "claude-opus-5-5")

# Local-analysis thresholds that decide when "auto" mode asks the AI for help
MIN_TEXT_CHARS = 80          # less text than this = effectively unreadable
MIN_OCR_CONFIDENCE = 0.60    # mean OCR confidence (0..1)
MIN_ANALYSIS_CONFIDENCE = 0.5  # local metadata confidence (0..1)

PAGE_TEXT_MIN_CHARS = 40     # PDF page with less embedded text gets OCR'd
OCR_DPI = 250
MAX_OCR_PAGES = 60
WORKERS = int(os.environ.get("DM_WORKERS", "2"))

PDF_EXTS = {".pdf"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".gif", ".webp", ".heic", ".heif"}



def write_problem(folder: Path, what: str) -> str | None:
    """None if `folder` exists (or can be created) and is writable; otherwise a plain-English diagnosis
    naming the user/group IDs involved — the usual cause on a NAS is a `user:` uid:gid mismatch."""
    import stat
    import tempfile
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder, prefix=".dm-write-test-"):
            pass
        return None
    except OSError as e:
        reason = e.strerror or str(e)
    uid = os.getuid() if hasattr(os, "getuid") else None
    gid = os.getgid() if hasattr(os, "getgid") else None
    target = folder if folder.exists() else next((p for p in folder.parents if p.exists()), folder)
    lines = [f"Cannot write to {folder} ({what}): {reason}."]
    try:
        st = target.stat()
    except OSError:
        st = None
    if st is not None:
        lines.append(f"  {target} is owned by uid {st.st_uid}, gid {st.st_gid}, permissions {stat.filemode(st.st_mode)}.")
    if uid is not None:
        lines.append(f"  This app is running as uid {uid}, gid {gid}.")
    suggestion = None
    if st is not None and uid is not None:
        if uid != st.st_uid and st.st_mode & stat.S_IWUSR:
            suggestion = f"{st.st_uid}:{st.st_gid}"          # the folder's owner can write
        elif gid != st.st_gid and st.st_mode & stat.S_IWGRP:
            suggestion = f"{uid}:{st.st_gid}"                # its group can write
    if suggestion:
        lines.append(f'  Docker / Synology fix: set   user: "{suggestion}"   in the compose file,')
        lines.append("  or give this user Read/Write on the shared folder (Synology: Control Panel > Shared Folder > Permissions).")
    else:
        lines.append("  Fix: give this user Read/Write on the folder (Synology: Control Panel > Shared Folder > Permissions;")
        lines.append("  elsewhere: chown/chmod it).")
    return "\n".join(lines)


def ensure_dirs():
    """Create the library folders; raise SystemExit with a clear message if they aren't writable."""
    problem = write_problem(DATA_DIR, "the library / DM_DATA_DIR")
    if problem:
        raise SystemExit("\n" + problem + "\n")
    for d in (FILES_DIR, INCOMING_DIR, THUMBS_DIR, TRASH_DIR):
        d.mkdir(parents=True, exist_ok=True)


try:  # best effort at import; ensure_dirs() at startup reports problems properly
    for _d in (FILES_DIR, INCOMING_DIR, THUMBS_DIR, TRASH_DIR):
        _d.mkdir(parents=True, exist_ok=True)
except OSError:
    pass

# USD per million tokens (input, output) — used for the usage counter's cost estimate.
# Cache writes bill at 1.25x input, cache reads at 0.1x input.
MODEL_PRICING = {
    "claude-fable-5-2": (8.00, 40.00),
    "claude-fable-5-1": (10.00, 50.00),
    "claude-fable-5": (10.00, 50.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-opus-4-7": (5.00, 25.00),
    "claude-opus-4-6": (5.00, 25.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-sonnet-4-6": (3.00, 15.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.00, 5.00),
}
# Models with a second rate card for long prompts: {model: (prompt_token_threshold, (input, output))}
LONG_PROMPT_PRICING = {
    "claude-haiku-5-5": (100_000, (0.50, 2.50)),
}

# Parts of each row in the document list that can be shown or hidden (⚙ Settings → Document list). All shown by default.
LIST_FIELDS = {
    "thumb": "Thumbnail",
    "type": "Type",
    "sender": "Sender",
    "date": "Document date",
    "added": "Date added",
    "pages": "Pages",
    "snippet": "Summary / search excerpt",
    "tags": "Tags",
    "amount": "Amount",
    "ai": "AI badge (read with AI)",
    "ocr": "OCR badge (scanned)",
    "asis": "As-is badge",
    "review": "Review badge",
}
LIST_FIELDS_OFF_BY_DEFAULT = {"added"}

# Offered in the Settings model picker
AI_MODEL_CHOICES = [
    ("claude-opus-5-5", "Claude Opus 5.5 — best on difficult scans and handwriting"),
    ("claude-sonnet-5-5", "Claude Sonnet 5.5 — strong and about half the cost of Opus"),
    ("claude-haiku-5-5", "Claude Haiku 5.5 — cheapest; good for clear documents"),
]
