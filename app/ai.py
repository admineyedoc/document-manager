"""Claude fallback for documents the local pipeline can't read or understand well.

Only called when local OCR/analysis is weak (auto mode), when forced per-document, or in 'always' mode.
Credentials: an API key entered in Settings (kept in the encrypted database), or ANTHROPIC_API_KEY in the
container's environment (which wins if both are set), or an `ant auth login` profile.
"""
import base64
import io
import json
import logging
import os
from pathlib import Path

import anthropic
from PIL import Image

from . import config
from .analyze import DOC_TYPES
from . import db, extract, vault
from .extract import load_image

log = logging.getLogger(__name__)

MAX_PDF_BYTES = 30 * 1024 * 1024
MAX_PDF_PAGES = 100
MAX_IMAGE_PAGES = 20
TYPE_KEYS = list(DOC_TYPES) + ["other"]

SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "Short descriptive title, e.g. 'Chase Checking Statement – March 2026'"},
        "doc_type": {"type": "string", "enum": TYPE_KEYS},
        "correspondent": {"type": "string", "description": "Organization or person who issued/sent the document; empty if unknown"},
        "document_date": {"type": "string", "description": "Primary date (statement/invoice/issue date) as YYYY-MM-DD; empty if none"},
        "total_amount": {"type": "string", "description": "Main amount (total/amount due/net pay) as a plain number like 1234.56; empty if none"},
        "account_last4": {"type": "string", "description": "Last 4 digits of the account/policy number; empty if none"},
        "summary": {"type": "string", "description": "1-3 sentence summary useful for search"},
        "tags": {"type": "array", "items": {"type": "string"}, "description": "3-8 short lowercase search tags"},
        "transcription": {"type": "string", "description": "Full plain-text transcription of the document when requested, otherwise empty"},
    },
    "required": ["title", "doc_type", "correspondent", "document_date", "total_amount",
                 "account_last4", "summary", "tags", "transcription"],
    "additionalProperties": False,
}

SYSTEM = (
    "You extract filing metadata from personal and business documents (bills, statements, receipts, tax forms, "
    "letters, contracts, medical paperwork). Read the attached document carefully, including handwriting and "
    "low-quality scans. Use the document's own primary date (statement, invoice or issue date), not due dates, "
    "when choosing document_date. Never include full account numbers, SSNs or other identifiers anywhere except "
    "the last four digits in account_last4 and inside the transcription if one is requested. "
    "Leave a field empty rather than guess."
)


class AIUnavailable(Exception):
    pass


class AIResultError(RuntimeError):
    """The call was made (and billed) but produced no usable result."""
    def __init__(self, msg: str, usage: dict):
        super().__init__(msg)
        self.usage = usage


# Models that accept the server-side refusal fallback (`fallbacks: "default"`). Haiku has none.
SERVER_FALLBACK_MODELS = ("claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5")


def _supports_server_fallback(model: str) -> bool:
    return any(model == m or model.endswith("." + m) for m in SERVER_FALLBACK_MODELS)


def _price_key(model: str) -> str | None:
    if model in config.MODEL_PRICING:
        return model
    # tolerate dated / platform-prefixed IDs, e.g. "anthropic.claude-opus-5-5"
    return next((k for k in sorted(config.MODEL_PRICING, key=len, reverse=True) if k in model), None)


def estimate_cost(model: str, input_tokens: int, output_tokens: int,
                  cache_write: int = 0, cache_read: int = 0) -> float | None:
    key = _price_key(model)
    if not key:
        return None
    pin, pout = config.MODEL_PRICING[key]
    long = config.LONG_PROMPT_PRICING.get(key)
    if long and input_tokens + cache_write + cache_read > long[0]:
        pin, pout = long[1]  # e.g. Haiku 5.5 bills prompts over 100K tokens at a higher rate
    return (input_tokens * pin + cache_write * pin * 1.25 + cache_read * pin * 0.1 + output_tokens * pout) / 1_000_000


def _usage(resp, requested_model: str) -> dict:
    u = resp.usage
    model = getattr(resp, "model", None) or requested_model  # a fallback model may have served the request
    d = {
        "model": model,
        "input_tokens": u.input_tokens or 0,
        "output_tokens": u.output_tokens or 0,
        "cache_write_tokens": getattr(u, "cache_creation_input_tokens", None) or 0,
        "cache_read_tokens": getattr(u, "cache_read_input_tokens", None) or 0,
    }
    d["cost_usd"] = estimate_cost(model, d["input_tokens"], d["output_tokens"],
                                  d["cache_write_tokens"], d["cache_read_tokens"])
    return d


KEY_SETTING = "anthropic_api_key"
NO_KEY = "No Anthropic API key. Add one in ⚙ Settings → AI assistance."


def _env_key() -> str | None:
    return os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN") or None


def saved_key() -> str | None:
    """The key entered in Settings, from the (encrypted) database; None if there's none or the library is locked."""
    try:
        return db.get_setting(KEY_SETTING) or None
    except Exception:
        return None


def key_source() -> str | None:
    """Where the credentials come from: "env" (compose file), "settings", "profile" (ant auth login) or None."""
    if _env_key():
        return "env"
    if saved_key():
        return "settings"
    if (Path.home() / ".config" / "anthropic").exists():
        return "profile"
    return None


def masked_key() -> str | None:
    key = _env_key() or saved_key()
    if not key:
        return None
    return f"{key[:7]}…{key[-4:]}" if len(key) > 16 else "…"


def credentials_available() -> bool:
    return key_source() is not None


_client = None
_client_key = None


def client() -> anthropic.Anthropic:
    """The SDK client; rebuilt when the key in Settings changes. The environment variable, if set, wins and is
    picked up by the SDK itself."""
    global _client, _client_key
    key = None if _env_key() else saved_key()
    if _client is None or key != _client_key:
        try:
            _client = (anthropic.Anthropic(api_key=key, timeout=300.0, max_retries=3) if key
                       else anthropic.Anthropic(timeout=300.0, max_retries=3))
        except Exception as e:  # no credentials resolved
            raise AIUnavailable(str(e)) from e
        _client_key = key
    return _client


def check_key(key: str) -> str | None:
    """Try a key with a free request (list the models). Returns None if it works, else a message for the person."""
    try:
        anthropic.Anthropic(api_key=key, timeout=20.0, max_retries=1).models.list(limit=1)
    except anthropic.AuthenticationError:
        return "Anthropic didn't accept that key. Check that you copied all of it."
    except anthropic.PermissionDeniedError:
        return "That key isn't allowed to use the API. Check its workspace and permissions in the Claude Console."
    except anthropic.APIConnectionError:
        return "Couldn't reach Anthropic to check the key. Check the server's internet connection."
    except anthropic.APIStatusError as e:
        return f"Anthropic couldn't check the key right now (error {e.status_code}). Try again shortly."
    return None


def _img_block(img: Image.Image) -> dict:
    img = img.convert("RGB")
    img.thumbnail((2000, 2000))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.standard_b64encode(buf.getvalue()).decode()}}


def _content_blocks(path: Path) -> list[dict]:
    raw = vault.read_bytes(path)
    if extract.is_pdf(raw):
        size = len(raw)
        with extract.open_pdf(raw) as doc:
            pages = doc.page_count
            if size <= MAX_PDF_BYTES and pages <= MAX_PDF_PAGES:
                data = base64.standard_b64encode(raw).decode()
                return [{"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}}]
            # Too big for a document block: send the first pages as images
            blocks = []
            for page in list(doc)[:MAX_IMAGE_PAGES]:
                pix = page.get_pixmap(dpi=150)
                blocks.append(_img_block(Image.open(io.BytesIO(pix.tobytes("png")))))
            return blocks
    return [_img_block(load_image(raw))]


def analyze_document(path: Path, local_text: str, want_transcription: bool, model: str) -> tuple[dict, dict]:
    """Ask Claude for structured metadata. Returns (result matching SCHEMA, usage).
    Raises AIResultError (carrying usage) when a billed call yields nothing usable."""
    if not credentials_available():
        raise AIUnavailable(NO_KEY)
    hint = local_text.strip()[:6000]
    instructions = (
        "Extract the filing metadata for this document.\n"
        + ("The local OCR result was poor, so also provide a complete, faithful transcription in `transcription`.\n"
           if want_transcription else "Leave `transcription` empty.\n")
        + (f"\nLocal OCR text (may contain errors):\n<ocr>\n{hint}\n</ocr>" if hint else "")
    )
    content = _content_blocks(path) + [{"type": "text", "text": instructions}]
    try:
        extra = {}
        if _supports_server_fallback(model):
            # On a safety decline, let the API retry on an appropriate fallback model
            extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        resp = client().beta.messages.create(
            model=model,
            max_tokens=16000,
            system=SYSTEM,
            messages=[{"role": "user", "content": content}],
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
            **extra,
        )
    except anthropic.AuthenticationError as e:
        raise AIUnavailable(f"Anthropic authentication failed: {e.message}") from e
    except anthropic.PermissionDeniedError as e:
        raise AIUnavailable(f"Anthropic permission denied: {e.message}") from e

    usage = _usage(resp, model)
    log.info("AI analysis: %s in / %s out tokens, ~$%.4f (%s)", usage["input_tokens"], usage["output_tokens"],
             usage["cost_usd"] or 0, usage["model"])
    if resp.stop_reason == "refusal":
        cat = getattr(resp.stop_details, "category", None) if resp.stop_details else None
        raise AIResultError(f"AI declined to process this document (category: {cat})", usage)
    if resp.stop_reason == "max_tokens":
        raise AIResultError("AI response was truncated (document too long for a single transcription)", usage)
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if not text:
        raise AIResultError("AI returned no content", usage)
    try:
        return json.loads(text), usage
    except json.JSONDecodeError as e:
        raise AIResultError(f"AI returned invalid JSON: {e}", usage) from e
