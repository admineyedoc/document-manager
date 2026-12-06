"""'Import as-is': for documents that are already named / processed elsewhere (e.g. by another AI tool).

- The file is never modified or renamed (only filed under files/<year>/ with its original name).
- No AI is called.
- Metadata comes from what the document already carries: the filename and the PDF's embedded
  metadata (Title / Subject / Keywords / Author). Fields still blank are filled by the free, offline
  rules so filters (type, year, sender) still work.
- Text is extracted for search (embedded text; on-device OCR only for pages without text).
"""
import re
from datetime import date
from pathlib import Path


from . import analyze

FN_DATE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})[-_. ]?(0[1-9]|1[0-2])(?:[-_. ]?(0[1-9]|[12]\d|3[01]))?(?!\d)")
JUNK_TITLES = re.compile(r"^(untitled|scan|document|microsoft word - |img_|image\d|\d+$)", re.I)


YEAR_ONLY = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")


def date_from_filename(stem: str) -> tuple[str | None, str | None]:
    """Returns (YYYY-MM-DD, precision) where precision is 'day', 'month', 'year' or None."""
    for m in FN_DATE.finditer(stem):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
        try:
            dt = date(y, mo, d)
        except ValueError:
            continue
        if 1950 <= y <= date.today().year + 1:
            return dt.isoformat(), ("day" if m.group(3) else "month")
    for m in YEAR_ONLY.finditer(stem):
        y = int(m.group(1))
        if 1950 <= y <= date.today().year + 1:
            return f"{y}-01-01", "year"
    return None, None


def resolve_date(stem: str, content_date: str | None) -> str | None:
    """Filename date wins; a partial one (year or year-month) is refined by the content date when they agree."""
    fn, precision = date_from_filename(stem)
    if not fn:
        return content_date
    if precision == "day" or not content_date:
        return fn
    prefix = fn[:7] if precision == "month" else fn[:4]
    return content_date if content_date.startswith(prefix) else fn


def title_from_filename(stem: str) -> str:
    t = FN_DATE.sub(" ", stem) if FN_DATE.search(stem) else stem
    t = re.sub(r"[_]+", " ", t)
    t = re.sub(r"(?<=\w)-(?=\w)", " ", t) if " " not in t.strip() else t
    t = re.sub(r"\s+", " ", t).strip(" -–.")
    return t or stem


def pdf_metadata(path: Path) -> dict:
    from . import extract, vault
    data = vault.read_bytes(path)
    if not extract.is_pdf(data):
        return {}
    try:
        with extract.open_pdf(data) as doc:
            md = doc.metadata or {}
    except Exception:
        return {}
    return {k: (md.get(k) or "").strip() for k in ("title", "subject", "keywords", "author")}


def build(path: Path, original_name: str, text: str, first_page: str, known: list[str]) -> dict:
    """Return document fields for an as-is import."""
    stem = Path(original_name).stem
    md = pdf_metadata(path)
    local = analyze.analyze(text, first_page, known)  # offline rules, used only to fill gaps

    title = md.get("title", "")
    if not title or JUNK_TITLES.match(title) or len(title) < 4:
        title = title_from_filename(stem)
        if JUNK_TITLES.match(title) or len(title) < 4:  # camera/scanner default names, e.g. IMG_4471
            title = local.title

    doc_date = resolve_date(stem, local.doc_date)

    # Sender: a known/well-known name in the filename or PDF author wins over content guesses
    name_text = f"{title_from_filename(stem)}\n{md.get('author', '')}"
    corr, conf = analyze.pick_correspondent(name_text, name_text, known)
    if conf < 0.85:
        corr = local.correspondent

    # Type: classify the filename + metadata first; fall back to the content
    meta_text = f"{stem} {md.get('title', '')} {md.get('subject', '')} {md.get('keywords', '')}".replace("_", " ")
    doc_type, score = analyze.classify(meta_text, meta_text)
    if doc_type == "other":
        doc_type = local.doc_type

    tags = [t.strip().lower() for t in re.split(r"[;,]", md.get("keywords", "")) if t.strip()]
    tags = analyze.make_tags(doc_type, doc_date, tags)

    return {
        "title": title,
        "doc_type": doc_type,
        "correspondent": corr,
        "doc_date": doc_date,
        "amount": local.amount,
        "account": local.account,
        "tags": ", ".join(tags),
        "summary": md.get("subject") or None,
        "confidence": None,
        "needs_review": 0,
    }
