"""Create ./secrets/* (random, git-ignored) used as Docker secrets. Existing files are never overwritten.

    python scripts/make_secrets.py                  # dev: random pepper/keys, empty Anthropic key
    ANTHROPIC_API_KEY=sk-... python scripts/make_secrets.py
"""
import os
import secrets
from pathlib import Path

d = Path(__file__).resolve().parents[1] / "secrets"
d.mkdir(exist_ok=True)
for name in ("ig_account_pepper", "ig_audit_key", "ig_token_key", "ig_ingest_secret"):
    p = d / name
    if p.exists():
        print(f"keep    {p.name}")
    else:
        p.write_text(secrets.token_urlsafe(48))
        print(f"created {p.name}")
p = d / "anthropic_api_key"
if not p.exists():
    p.write_text(os.environ.get("ANTHROPIC_API_KEY", ""))
    print(f"created {p.name} ({'with key' if os.environ.get('ANTHROPIC_API_KEY') else 'EMPTY -> templated investigator briefs'})")
print("\nIMPORTANT: back up ig_account_pepper — without it stored account hashes can no longer be matched.")
