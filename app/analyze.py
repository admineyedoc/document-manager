"""Local, rule-based document analysis: type, date, correspondent, amount, account, title, filename."""
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date

# ----------------------------------------------------------------------------- document types

DOC_TYPES: dict[str, tuple[str, list[tuple[str, float]]]] = {
    "invoice": ("Invoice", [("invoice", 3), ("invoice number", 4), ("invoice #", 4), ("bill to", 2),
                            ("amount due", 2), ("remit to", 2), ("subtotal", 1), ("terms", 0.5), ("po number", 1)]),
    "receipt": ("Receipt", [("receipt", 3), ("thank you for your purchase", 3), ("thank you for shopping", 3),
                            ("change due", 3), ("cashier", 2), ("order total", 2), ("items sold", 2),
                            ("visa", 0.5), ("mastercard", 0.5), ("subtotal", 1), ("order #", 1)]),
    "bank_statement": ("Bank Statement", [("statement period", 3), ("beginning balance", 3), ("ending balance", 3),
                                          ("deposits and additions", 3), ("withdrawals", 2), ("checking", 2),
                                          ("savings", 1), ("account summary", 2), ("daily balance", 2)]),
    "credit_card_statement": ("Credit Card Statement", [("minimum payment due", 4), ("credit limit", 3),
                                                        ("available credit", 3), ("new balance", 2),
                                                        ("payment due date", 2), ("purchases", 1), ("apr", 1),
                                                        ("cash advance", 2), ("rewards", 1)]),
    "investment_statement": ("Investment Statement", [("portfolio", 2), ("dividends", 2), ("brokerage", 3),
                                                      ("holdings", 2), ("market value", 3), ("shares", 1),
                                                      ("ira", 2), ("401(k)", 3), ("capital gains", 2)]),
    "tax_document": ("Tax Document", [("form w-2", 5), ("w-2", 3), ("1099", 4), ("form 1040", 5), ("1098", 4),
                                      ("internal revenue service", 3), ("irs", 2), ("tax year", 2),
                                      ("taxable", 1), ("withholding", 1), ("employer identification number", 2),
                                      ("property tax", 3), ("tax return", 3)]),
    "pay_stub": ("Pay Stub", [("pay stub", 4), ("earnings statement", 4), ("gross pay", 3), ("net pay", 3),
                              ("ytd", 1), ("pay period", 2), ("pay date", 2), ("deductions", 1),
                              ("federal withholding", 1), ("regular hours", 2)]),
    "utility_bill": ("Utility Bill", [("kwh", 3), ("electric", 2), ("gas service", 2), ("water", 1), ("meter", 2),
                                      ("usage", 1), ("service address", 2), ("utility", 2), ("internet", 1),
                                      ("sewer", 2), ("therms", 3), ("billing period", 1)]),
    "insurance": ("Insurance", [("policy number", 3), ("insured", 2), ("premium", 2), ("coverage", 2),
                                ("deductible", 1), ("declarations", 2), ("policyholder", 3), ("insurance", 2),
                                ("claim number", 2)]),
    "medical": ("Medical", [("patient", 3), ("diagnosis", 3), ("explanation of benefits", 5), ("provider", 1),
                            ("date of service", 3), ("physician", 2), ("prescription", 2), ("clinic", 1),
                            ("hospital", 1), ("cpt", 1), ("lab results", 3), ("immunization", 3)]),
    "contract": ("Contract", [("agreement", 3), ("hereby", 2), ("whereas", 3), ("terms and conditions", 2),
                              ("signature", 1), ("party", 1), ("effective date", 2), ("shall", 1),
                              ("lease", 2), ("landlord", 2), ("tenant", 2)]),
    "legal": ("Legal", [("court", 3), ("plaintiff", 4), ("defendant", 4), ("attorney", 2), ("notary", 3),
                        ("affidavit", 4), ("deed", 3), ("power of attorney", 4), ("last will", 4), ("trust", 1)]),
    "vehicle": ("Vehicle", [("vin", 3), ("vehicle identification", 4), ("odometer", 3), ("registration", 2),
                            ("title", 0.5), ("dmv", 3), ("make", 0.5), ("model year", 2)]),
    "letter": ("Letter", [("dear", 3), ("sincerely", 3), ("regards", 2), ("re:", 1)]),
    "manual": ("Manual", [("warranty", 2), ("user guide", 4), ("instructions", 2), ("manual", 3),
                          ("troubleshooting", 2), ("specifications", 1), ("safety precautions", 2)]),
    "id_document": ("ID Document", [("passport", 4), ("driver license", 4), ("driver's license", 4),
                                    ("date of birth", 2), ("identification card", 4), ("social security", 2)]),
    "report": ("Report", [("report", 2), ("results", 1), ("findings", 2), ("analysis", 1), ("conclusion", 2)]),
}
TYPE_LABELS = {k: v[0] for k, v in DOC_TYPES.items()} | {"other": "Document"}
_TYPE_PATTERNS = {
    k: [(re.compile(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])"), w) for kw, w in kws]
    for k, (_, kws) in DOC_TYPES.items()
}
TYPE_TAGS = {
    "invoice": ["finance", "bills"], "receipt": ["finance", "purchases"], "bank_statement": ["finance", "banking"],
    "credit_card_statement": ["finance", "credit card"], "investment_statement": ["finance", "investments"],
    "tax_document": ["finance", "taxes"], "pay_stub": ["finance", "income"], "utility_bill": ["bills", "home"],
    "insurance": ["insurance"], "medical": ["health"], "contract": ["legal"], "legal": ["legal"],
    "vehicle": ["auto"], "id_document": ["identity"],
}


def classify(text: str, first_page: str) -> tuple[str, float]:
    """Keyword scoring; text on the first page counts double. Returns (type, score)."""
    body, head = text.lower(), first_page.lower()
    scores = {}
    for t, pats in _TYPE_PATTERNS.items():
        s = 0.0
        for pat, w in pats:
            n_body = min(len(pat.findall(body)), 3)
            n_head = min(len(pat.findall(head)), 2)
            s += w * (n_body + n_head)
        scores[t] = s
    best = max(scores, key=scores.get)
    return (best, scores[best]) if scores[best] >= 5 else ("other", scores[best])


# ----------------------------------------------------------------------------- dates

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
DATE_PATTERNS = [
    ("ymd", re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b")),
    ("mdy", re.compile(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4}|\d{2})\b")),
    ("Mdy", re.compile(r"\b" + _MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", re.I)),
    ("dMy", re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+" + _MON + r",?\s+(\d{4})\b", re.I)),
    ("My", re.compile(r"\b" + _MON + r",?\s+(\d{4})\b", re.I)),
]
DATE_LABELS = re.compile(
    r"(statement date|invoice date|date of invoice|bill(?:ing)? date|issue date|date issued|issued on|"
    r"date of service|service date|pay date|check date|closing date|period ending|statement period|"
    r"billing period|service period|"
    r"order date|purchase date|transaction date|effective date|date signed|dated|date)\s*[:#]?",
    re.I)
LABEL_RANK = {"statement date": 0, "invoice date": 0, "date of invoice": 0, "bill date": 0, "billing date": 0,
              "issue date": 1, "date issued": 1, "issued on": 1, "pay date": 1, "check date": 1,
              "closing date": 1, "date of service": 2, "service date": 2, "order date": 2,
              "purchase date": 2, "transaction date": 2, "period ending": 2, "statement period": 1,
              "billing period": 3, "service period": 3,
              "effective date": 3, "date signed": 3, "dated": 3, "date": 4}


PERIOD_LABELS = {"statement period", "billing period", "service period", "period"}
TAX_YEAR_RE = re.compile(r"(?:tax year|form (?:w-2|1099[\w-]*|1098[\w-]*|1040[\w-]*)|w-2 wage and tax statement)\D{0,40}?((?:19|20)\d{2})\b"
                         r"|\b((?:19|20)\d{2})\s+(?:form\s+)?(?:w-2|1099|1098|1040)\b", re.I)


def tax_year(text: str) -> str | None:
    m = TAX_YEAR_RE.search(text[:6000])
    return (m.group(1) or m.group(2)) if m else None


def _mk_date(y: int, m: int, d: int) -> date | None:
    if y < 100:
        y += 2000 if y <= (date.today().year % 100) + 1 else 1900
    if not (1950 <= y <= date.today().year + 2):
        return None
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _parse_match(kind: str, m: re.Match) -> date | None:
    g = m.groups()
    if kind == "ymd":
        return _mk_date(int(g[0]), int(g[1]), int(g[2]))
    if kind == "mdy":
        a, b, y = int(g[0]), int(g[1]), int(g[2])
        return _mk_date(y, a, b) or _mk_date(y, b, a)  # US first, then D/M/Y
    if kind == "Mdy":
        return _mk_date(int(g[2]), MONTHS[g[0][:3].lower()], int(g[1]))
    if kind == "dMy":
        return _mk_date(int(g[2]), MONTHS[g[1][:3].lower()], int(g[0]))
    if kind == "My":
        return _mk_date(int(g[1]), MONTHS[g[0][:3].lower()], 1)
    return None


def find_dates(text: str) -> list[tuple[int, date, str]]:
    """All dates in text as (position, date, kind), de-duplicated by overlapping span."""
    found, spans = [], []
    for kind, pat in DATE_PATTERNS:
        for m in pat.finditer(text):
            if any(s <= m.start() < e or s < m.end() <= e for s, e in spans):
                continue
            d = _parse_match(kind, m)
            if d:
                spans.append((m.start(), m.end()))
                found.append((m.start(), d, kind))
    return sorted(found)


def pick_date(text: str, first_page: str) -> tuple[date | None, float]:
    """Prefer dates next to a label ('Statement Date: ...'); otherwise the most common date on page 1."""
    head = first_page or text[:4000]
    dates = find_dates(head)
    if not dates:
        dates = find_dates(text[:20000])
        if not dates:
            return None, 0.0
    labeled = []
    for lm in DATE_LABELS.finditer(head):
        label = lm.group(1).lower()
        for i, (pos, d, kind) in enumerate(dates):
            if 0 <= pos - lm.end() <= 40:
                # "Statement Period: Feb 1 - Feb 28" -> the period's end date identifies the statement
                if label in PERIOD_LABELS and i + 1 < len(dates) and dates[i + 1][0] - pos <= 45:
                    d = dates[i + 1][1]
                labeled.append((LABEL_RANK.get(label, 4), pos, d))
                break
    if labeled:
        labeled.sort()
        return labeled[0][2], 0.95 if labeled[0][0] < 4 else 0.8
    full = [d for _, d, k in dates if k != "My"]
    if full:
        common = Counter(full).most_common(1)[0]
        return (common[0], 0.7) if common[1] > 1 else (full[0], 0.6)
    return dates[0][1], 0.5


# ----------------------------------------------------------------------------- amounts & account

MONEY = r"\$?\s?(-?\d{1,3}(?:,\d{3})*(?:\.\d{2})|-?\d+\.\d{2})"
AMOUNT_LABELS = re.compile(
    r"(amount due|total amount due|total due|balance due|new balance|ending balance|closing balance|"
    r"grand total|amount paid|total amount|net pay|order total|invoice total|total charges|total)\b"
    r"(?:[^\n\d$-]{0,30}|[^\n$]{0,30}?(?=\$))" + MONEY, re.I)
AMOUNT_RANK = ["amount due", "total amount due", "total due", "balance due", "new balance", "ending balance",
               "closing balance", "grand total",
               "invoice total", "order total", "net pay", "amount paid", "total amount", "total charges", "total"]
ANY_MONEY = re.compile(r"\$\s?(-?\d{1,3}(?:,\d{3})*(?:\.\d{2})?)")


def pick_amount(text: str) -> float | None:
    hits = []
    for m in AMOUNT_LABELS.finditer(text[:30000]):
        label = re.sub(r"\s+", " ", m.group(1).lower())
        try:
            val = float(m.group(2).replace(",", ""))
        except ValueError:
            continue
        rank = AMOUNT_RANK.index(label) if label in AMOUNT_RANK else len(AMOUNT_RANK)
        hits.append((rank, m.start(), val))
    if hits:
        hits.sort()
        return hits[0][2]
    vals = [float(v.replace(",", "")) for v in ANY_MONEY.findall(text[:30000])]
    return max(vals) if vals else None


ACCOUNT_RE = re.compile(
    r"(?:account|acct|policy|member|card)\s*(?:number|no\.?|#|ending in|ending)?\s*[:#]?\s*"
    r"([Xx*•\-\s\d]{4,30}\d{4})\b", re.I)


def pick_account(text: str) -> str | None:
    m = ACCOUNT_RE.search(text[:8000])
    if m:
        digits = re.sub(r"\D", "", m.group(1))
        if len(digits) >= 4:
            return digits[-4:]
    return None


# ----------------------------------------------------------------------------- correspondent

KNOWN_ORGS = {
    r"jp ?morgan chase|chase bank|\bchase\b": "Chase", r"bank of america": "Bank of America",
    r"wells fargo": "Wells Fargo", r"\bciti(?:bank)?\b": "Citi", r"capital one": "Capital One",
    r"american express|\bamex\b": "American Express", r"discover (?:card|bank|financial)": "Discover",
    r"u\.?s\.? bank\b": "U.S. Bank", r"\bpnc bank\b": "PNC", r"\bfidelity\b": "Fidelity",
    r"\bvanguard\b": "Vanguard", r"charles schwab|\bschwab\b": "Charles Schwab",
    r"internal revenue service|department of the treasury": "IRS",
    r"social security administration": "Social Security Administration",
    r"\bcomcast\b|\bxfinity\b": "Xfinity", r"\bverizon\b": "Verizon", r"\bat&t\b": "AT&T",
    r"t-mobile": "T-Mobile", r"pacific gas and electric|\bpg&e\b": "PG&E", r"duke energy": "Duke Energy",
    r"state farm": "State Farm", r"\bgeico\b": "GEICO", r"\bprogressive\b": "Progressive",
    r"\ballstate\b": "Allstate", r"blue cross|blue shield": "Blue Cross Blue Shield", r"\baetna\b": "Aetna",
    r"\bcigna\b": "Cigna", r"unitedhealthcare|united healthcare": "UnitedHealthcare",
    r"kaiser permanente": "Kaiser Permanente", r"amazon\.com|\bamazon\b": "Amazon", r"apple inc|\bapple\.com": "Apple",
    r"\bcostco\b": "Costco", r"\bwalmart\b": "Walmart", r"\btarget\b": "Target", r"home depot": "Home Depot",
    r"\blowe'?s\b": "Lowe's", r"\bpaypal\b": "PayPal", r"\bvenmo\b": "Venmo", r"\busaa\b": "USAA",
    r"\bnavy federal\b": "Navy Federal", r"\bally bank\b": "Ally", r"\bsynchrony\b": "Synchrony",
}
_KNOWN = [(re.compile(p, re.I), n) for p, n in KNOWN_ORGS.items()]
GENERIC_DOMAINS = {"gmail", "yahoo", "outlook", "hotmail", "icloud", "aol", "google", "adobe", "docusign",
                   "microsoft", "live", "me", "mac", "proton", "protonmail"}
ORG_SUFFIX = re.compile(
    r"^[A-Z0-9][\w&.,'\- ]{1,50}\b(Inc\.?|LLC|L\.L\.C\.|Ltd\.?|Corp\.?|Corporation|Company|Co\.|Bank|"
    r"Credit Union|Insurance|Hospital|Clinic|Medical Center|University|College|Services|Group|Associates|"
    r"Partners|Energy|Electric|Utilities|Mortgage|Financial|Health|Pharmacy)\b", re.M)
SKIP_LINE = re.compile(r"(page \d|statement|invoice|receipt|^date|account|total|balance|www\.|http|@|\d{3}[-.\s]\d{4})", re.I)


def _clean_org(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip(" ,.-:")
    return s[:60]


ISSUER_LABEL = re.compile(
    r"^\s*(?:employer(?:'s name)?|payer(?:'s name)?|issued by|from|provider|merchant|seller|vendor|company|lender)"
    r"\s*[:\-]\s*([A-Za-z0-9][^\n]{2,60})$", re.I | re.M)


def pick_correspondent(text: str, first_page: str, known: list[str]) -> tuple[str | None, float]:
    head = (first_page or text[:4000])[:4000]
    # 0) explicitly labeled issuer ("Employer: Globex Corporation")
    lm = ISSUER_LABEL.search(head)
    if lm:
        val = re.split(r"\s{2,}|,\s*\d", lm.group(1))[0]
        if sum(ch.isalpha() for ch in val) >= 3:
            return _clean_org(val), 0.85
    # 1) correspondents already in the library (learned from earlier docs / user edits)
    best = None
    for name in known:
        if len(name) < 3:
            continue
        m = re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", head, re.I)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), name)
    if best:
        return best[1], 0.9
    # 2) well-known organizations
    hits = [(m.start(), n) for p, n in _KNOWN for m in [p.search(head)] if m]
    if hits:
        return min(hits)[1], 0.85
    # 3) company-looking line near the top ("Acme Plumbing LLC")
    top = "\n".join(head.splitlines()[:25])
    m = ORG_SUFFIX.search(top)
    if m:
        return _clean_org(m.group(0)), 0.75
    # 4) web / email domain
    dm = re.search(r"(?:www\.|@|https?://)([a-z0-9\-]+)\.(?:com|org|net|gov|edu|us|io|co)\b", head, re.I)
    if dm and dm.group(1).lower() not in GENERIC_DOMAINS:
        d = dm.group(1)
        return (d.upper() if len(d) <= 4 else d.replace("-", " ").title()), 0.65
    # 5) first prominent line of the page (letterhead)
    for line in head.splitlines()[:8]:
        line = line.strip()
        letters = sum(ch.isalpha() for ch in line)
        if 3 <= len(line) <= 40 and letters / max(len(line), 1) > 0.7 and not SKIP_LINE.search(line):
            return _clean_org(line.title() if line.isupper() else line), 0.35
    return None, 0.0


# ----------------------------------------------------------------------------- result

@dataclass
class Analysis:
    doc_type: str = "other"
    doc_date: str | None = None
    correspondent: str | None = None
    amount: float | None = None
    account: str | None = None
    title: str = "Untitled document"
    tags: list[str] = field(default_factory=list)
    confidence: float = 0.0
    details: dict = field(default_factory=dict)


def make_title(doc_type: str, correspondent: str | None, d: str | None) -> str:
    label = TYPE_LABELS.get(doc_type, "Document")
    when = ""
    if d:
        y, m, _ = d.split("-")
        when = f" – {date(int(y), int(m), 1):%B %Y}"
    return f"{correspondent} {label}{when}" if correspondent else f"{label}{when}"


def make_tags(doc_type: str, d: str | None, existing: list[str] | None = None) -> list[str]:
    tags = list(existing or [])
    tags += TYPE_TAGS.get(doc_type, [])
    if d:
        tags.append(d[:4])
    out, seen = [], set()
    for t in tags:
        k = t.strip().lower()
        if k and k not in seen:
            seen.add(k)
            out.append(k)
    return out


def split_tags(tags: str | None) -> list[str]:
    return [t.strip().lower() for t in (tags or "").split(",") if t.strip()]


def join_tags(*groups) -> str:
    """Comma-separated tags from several lists or comma-separated strings: lower case, no repeats, in order."""
    out: list[str] = []
    for g in groups:
        for t in split_tags(g) if isinstance(g, str) or g is None else g:
            t = t.strip().lower()
            if t and t not in out:
                out.append(t)
    return ", ".join(out)


def analyze(text: str, first_page: str, known_correspondents: list[str]) -> Analysis:
    a = Analysis()
    if not text.strip():
        return a
    a.doc_type, type_score = classify(text, first_page)
    d, date_conf = pick_date(text, first_page)
    a.doc_date = d.isoformat() if d else None
    if a.doc_type == "tax_document":
        ty = tax_year(text)
        if ty and (not d or date_conf < 0.9):
            a.doc_date, date_conf = f"{ty}-12-31", 0.85  # tax documents are filed by tax year
    a.correspondent, corr_conf = pick_correspondent(text, first_page, known_correspondents)
    if a.doc_type in ("invoice", "receipt", "bank_statement", "credit_card_statement", "utility_bill",
                      "pay_stub", "insurance", "medical", "tax_document", "other"):
        a.amount = pick_amount(text)
    a.account = pick_account(text)
    type_conf = 0.0 if a.doc_type == "other" else min(1.0, type_score / 12)
    a.confidence = round(0.35 * type_conf + 0.3 * date_conf + 0.35 * corr_conf, 3)
    a.title = make_title(a.doc_type, a.correspondent, a.doc_date)
    a.tags = make_tags(a.doc_type, a.doc_date)
    a.details = {"type_score": type_score, "type_conf": round(type_conf, 2),
                 "date_conf": date_conf, "correspondent_conf": corr_conf}
    return a


# ----------------------------------------------------------------------------- filenames

def slug(s: str, maxlen=40) -> str:
    s = re.sub(r"[^\w\s&-]", "", s, flags=re.UNICODE).strip()
    s = re.sub(r"[\s_]+", "-", s)
    return s[:maxlen].strip("-") or "Unknown"


def make_filename(doc_type: str, correspondent: str | None, doc_date: str | None,
                  amount: float | None, ext: str) -> str:
    parts = [doc_date or "undated", slug(correspondent or "Unknown"), slug(TYPE_LABELS.get(doc_type, "Document"))]
    if amount is not None and doc_type in ("invoice", "receipt", "utility_bill"):
        parts.append(f"{amount:.2f}")
    return "_".join(parts) + ext.lower()
