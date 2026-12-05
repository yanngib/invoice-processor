"""Submit extractor JSON files to the ingest API with the machine HMAC signature.

    python scripts/send_invoice.py invoice.json [more.json | dir/] [--url http://localhost:8000] [--secret ...]

Each file is either a bare InvoiceIn document or a scenario file ({"invoice": {...}}).
The secret defaults to $IG_INGEST_SECRET, or the contents of secrets/ig_ingest_secret.
"""
import argparse
import json
import os
import sys
import time
import hashlib
import hmac
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--secret", default=os.environ.get("IG_INGEST_SECRET"))
    a = ap.parse_args()
    secret = a.secret or (ROOT / "secrets" / "ig_ingest_secret").read_text().strip()
    files = []
    for p in map(Path, a.paths):
        files += sorted(p.glob("*.json")) if p.is_dir() else [p]
    rc = 0
    for f in files:
        doc = json.loads(f.read_text(encoding="utf-8"))
        body = json.dumps(doc.get("invoice", doc)).encode()
        ts = str(time.time())
        sig = hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
        req = urllib.request.Request(a.url.rstrip("/") + "/ingest/invoices", data=body, method="POST",
                                     headers={"Content-Type": "application/json", "X-Timestamp": ts, "X-Signature": sig})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                res = json.loads(r.read())
                print(f"{f.name:<52} {res['status']:<13} {', '.join(res.get('finding_codes', [])) or '-'}")
        except urllib.error.HTTPError as e:
            print(f"{f.name:<52} HTTP {e.code}: {e.read().decode()[:200]}")
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
