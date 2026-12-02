"""End-to-end smoke test against a running Document Manager.

    python tests/smoke_test.py [http://127.0.0.1:8765]

Generates sample documents (text PDF, scanned image, sideways scan, as-is import), uploads them,
waits for processing and checks the results. Uses only the stdlib + PyMuPDF + Pillow (already
dependencies). Never calls the AI: it switches AI mode off for the run and restores it afterwards.
Run it against an empty/test library — it adds documents. Set DM_USERNAME / DM_PASSWORD in the
environment to the app's sign-in (sent as HTTP Basic auth).
"""
import base64
import io
import json
import os
import sys
import time
import urllib.request
import uuid

import pymupdf
from PIL import Image

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765").rstrip("/")
RUN = uuid.uuid4().hex[:6]  # makes files unique so repeated runs aren't deduplicated


AUTH = {}
if os.environ.get("DM_PASSWORD"):
    token = base64.b64encode(f"{os.environ.get('DM_USERNAME', 'admin')}:{os.environ['DM_PASSWORD']}".encode()).decode()
    AUTH = {"Authorization": f"Basic {token}"}


def call(method, path, body=None, headers=None):
    req = urllib.request.Request(BASE + path, data=body, method=method, headers={**AUTH, **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read() or b"null")


def upload(files: dict[str, bytes], mode="analyze"):
    boundary = uuid.uuid4().hex
    parts = []
    for name, data in files.items():
        parts += [f"--{boundary}\r\n".encode(),
                  f'Content-Disposition: form-data; name="files"; filename="{name}"\r\n'.encode(),
                  b"Content-Type: application/octet-stream\r\n\r\n", data, b"\r\n"]
    parts.append(f"--{boundary}--\r\n".encode())
    return call("POST", f"/api/upload?mode={mode}", b"".join(parts),
                {"Content-Type": f"multipart/form-data; boundary={boundary}"})["results"]


def pdf(lines) -> pymupdf.Document:
    d = pymupdf.open()
    p = d.new_page()
    y = 70
    for size, text in lines:
        p.insert_text((60, y), text, fontsize=size)
        y += size + 10
    return d


def png_of(doc, rotate=0) -> bytes:
    img = Image.open(io.BytesIO(doc[0].get_pixmap(dpi=200).tobytes("png"))).convert("RGB")
    if rotate:
        img = img.rotate(rotate, expand=True, fillcolor="white")
    b = io.BytesIO()
    img.save(b, format="PNG")
    return b.getvalue()


def main():
    settings = call("GET", "/api/settings")
    print("Server:", BASE, "| OCR:", settings.get("ocr_engine"), "| AI mode:", settings["ai_mode"])
    prev_mode = settings["ai_mode"]
    call("PUT", "/api/settings", json.dumps({"ai_mode": "off"}).encode(), {"Content-Type": "application/json"})
    try:
        invoice = pdf([(20, "Acme Plumbing LLC"), (16, "INVOICE"), (11, f"Invoice Number: {RUN}"),
                       (11, "Invoice Date: 03/14/2026"), (11, "Bill To: Customer"),
                       (11, "Water heater replacement  $1,180.00"), (11, "Subtotal $1,500.00"),
                       (12, "Amount Due: $1,545.00"), (10, "Please remit to Acme Plumbing LLC. Terms: Net 30")])
        bank = pdf([(20, "WELLS FARGO"), (12, "Everyday Checking"),
                    (11, "Statement Period: February 1, 2026 - February 28, 2026"),
                    (11, "Account Number: XXXXXX4821"), (11, "Account Summary"),
                    (11, "Beginning balance on 2/1   $4,210.55"), (11, "Deposits and additions   $6,300.00"),
                    (11, "Withdrawals and subtractions   $5,912.10"), (11, "Ending balance on 2/28   $4,598.45"),
                    (11, "Daily balance summary"), (9, f"ref {RUN}")])
        w2 = pdf([(18, "Form W-2 Wage and Tax Statement 2025"), (11, "Employer identification number 12-3456789"),
                  (11, "Employer: Globex Corporation"), (11, "Wages, tips, other compensation  85,000.00"),
                  (11, "Federal income tax withheld  12,400.00"),
                  (10, "Department of the Treasury - Internal Revenue Service"), (9, f"ref {RUN}")])
        asis = pdf([(14, "Annual statement"), (11, f"ref {RUN}")])
        asis.set_metadata({"title": "Chase Sapphire statement June 2024", "keywords": "credit card; chase"})

        results = upload({f"scan_{RUN}.pdf": invoice.tobytes(), f"IMG_{RUN}.png": png_of(bank),
                          f"sideways_{RUN}.png": png_of(w2, rotate=90)})
        results += upload({f"2024-06-15_Chase_Statement_{RUN}.pdf": asis.tobytes()}, mode="asis")
        ids = {r["file"].split("_")[0]: r["id"] for r in results}
        assert all("id" in r for r in results), results

        deadline = time.time() + 240
        docs = {}
        while time.time() < deadline:
            docs = {k: call("GET", f"/api/documents/{i}") for k, i in ids.items()}
            if all(d["status"] in ("done", "error") for d in docs.values()):
                break
            time.sleep(2)

        checks = [
            ("text PDF invoice renamed", docs["scan"]["stored_name"] == "2026-03-14_Acme-Plumbing-LLC_Invoice_1545.00.pdf"),
            ("scanned statement: OCR + sender", docs["IMG"]["correspondent"] == "Wells Fargo"
             and docs["IMG"]["doc_type"] == "bank_statement"),
            ("scanned statement: period end date", docs["IMG"]["doc_date"] == "2026-02-28"),
            ("scanned statement: ending balance", docs["IMG"]["amount"] == 4598.45),
            ("sideways scan straightened + read", docs["sideways"]["correspondent"] == "Globex Corporation"
             and docs["sideways"]["doc_date"] == "2025-12-31"),
            ("as-is import keeps name", docs["2024-06-15"]["stored_name"] == f"2024-06-15_Chase_Statement_{RUN}.pdf"
             and docs["2024-06-15"]["import_mode"] == "asis"),
            ("as-is uses PDF metadata", docs["2024-06-15"]["title"] == "Chase Sapphire statement June 2024"),
            ("full-text search finds OCR text", call("GET", "/api/documents?q=everyday%20checking")["total"] >= 1),
            ("no AI was used", not any(d["ai_used"] for d in docs.values())),
        ]
        failed = 0
        for name, ok in checks:
            print(("PASS " if ok else "FAIL ") + name)
            failed += not ok
        if failed:
            for k, d in docs.items():
                print(k, {f: d[f] for f in ("status", "stored_name", "doc_type", "correspondent", "doc_date",
                                            "amount", "ocr_confidence", "error")})
                print("   text:", (d.get("content") or "")[:300].replace("\n", " | "))
        print(f"{len(checks) - failed}/{len(checks)} checks passed")
        return 1 if failed else 0
    finally:
        call("PUT", "/api/settings", json.dumps({"ai_mode": prev_mode}).encode(), {"Content-Type": "application/json"})


if __name__ == "__main__":
    sys.exit(main())
