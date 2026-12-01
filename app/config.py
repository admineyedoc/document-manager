"""Paths and tunables. Override with environment variables."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DM_DATA_DIR", BASE_DIR / "data")).expanduser()
FILES_DIR = DATA_DIR / "files"        # renamed, filed documents (by year)
INCOMING_DIR = DATA_DIR / "incoming"  # uploads waiting to be processed
THUMBS_DIR = DATA_DIR / "thumbs"
DB_PATH = DATA_DIR / "documents.db"

HOST = os.environ.get("DM_HOST", "127.0.0.1")  # Docker sets 0.0.0.0 (publish the port to 127.0.0.1 only)
PORT = int(os.environ.get("DM_PORT", "8765"))

# Optional login (HTTP Basic auth). Set DM_PASSWORD whenever the app is reachable from other devices
# (NAS, server). Use HTTPS in front of it (e.g. Synology reverse proxy) so the password isn't sent in clear.
AUTH_USERNAME = os.environ.get("DM_USERNAME", "admin")
AUTH_PASSWORD = os.environ.get("DM_PASSWORD") or None

# Default scanner inbox (watch folder); can be changed in Settings. Docker uses /inbox.
DEFAULT_WATCH_DIR = os.environ.get("DM_WATCH_DIR", str(Path.home() / "Scanner Inbox"))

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

for d in (FILES_DIR, INCOMING_DIR, THUMBS_DIR):
    d.mkdir(parents=True, exist_ok=True)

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
