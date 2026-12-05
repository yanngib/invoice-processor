"""Onboarding seed (the only writer of semantic memory besides admin/review actions)."""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

from .quarantine.identifiers import normalize_account, normalize_phone
from .schemas import VendorProfile
from .security.auth import hash_password
from .security.hashing import account_hmac, phone_hmac
from .services import Services

DEFAULT_USERS = [("viewer1", "viewer"), ("reviewer1", "reviewer"), ("reviewer2", "reviewer"),
                 ("approver1", "approver"), ("approver2", "approver"), ("admin1", "admin")]


def seed_users(svc: Services, password: str | None = None) -> bool:
    """Create demo users if the users table is empty. In prod, IG_SEED_PASSWORD is mandatory."""
    if svc.db.one("SELECT 1 AS x FROM users LIMIT 1"):
        return False
    pw = password or os.environ.get("IG_SEED_PASSWORD")
    if not pw:
        if svc.settings.env == "prod":
            raise RuntimeError("IG_SEED_PASSWORD required in prod to create the first users")
        pw = "changeme"
    for u, role in DEFAULT_USERS:
        svc.store.upsert_user(u, hash_password(pw), role)
    return True


def seed_vendors(svc: Services, path: str = "data/seed_vendors.json", by: str = "onboarding") -> int:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    pepper = svc.settings.account_pepper
    for v in doc["vendors"]:
        profile = VendorProfile.model_validate(v["profile"])
        svc.store.upsert_vendor(profile, by)
        svc.store.add_vault_account(profile.vendor_id, v["iban"], v["holder"], profile.country, by)
        for po in v.get("pos", []):
            svc.store.upsert_po(po["po_number"], profile.vendor_id, po["currency"], po["total"], po.get("billed", 0.0))
        for h in v.get("history", []):
            _insert_history(svc, profile, v["iban"], h)
    t = doc.get("threats", {})
    for acct, why in t.get("accounts", []):
        n = normalize_account(acct)
        svc.store.add_threat("account", account_hmac(pepper, n), f"acct …{n[-4:]}", None, by, why)
    for dom, why in t.get("domains", []):
        svc.store.add_threat("domain", dom.lower(), dom, None, by, why)
    for ph, why in t.get("phones", []):
        e164 = normalize_phone(ph)
        svc.store.add_threat("phone", phone_hmac(pepper, e164), "sender number", None, by, why)
    return len(doc["vendors"])


def _insert_history(svc: Services, p: VendorProfile, iban: str, h: dict[str, Any]) -> None:
    norm = normalize_account(iban)
    iid = "hist_" + uuid.uuid4().hex[:10]
    ts = h["received_at"]
    svc.db.execute(
        "INSERT INTO invoices(invoice_id, submission_id, idempotency_key, payload_hash, vendor_id, claimed_vendor_id, channel, "
        "number, invoice_date, period_start, period_end, currency, amount, po_number, received_at, account_hmac, account_last4, "
        "sender_domain, sender_phone_hmac, text_signals_json, normalized_json, trust, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (iid, iid, iid, "seed", p.vendor_id, p.vendor_id, p.channels[0], h["number"], ts[:10], h["period_start"],
         h["period_end"], p.currency, h["amount"], None, ts,
         account_hmac(svc.settings.account_pepper, norm), norm[-4:], p.domains[0], None, "{}", "{}", "human_verified", ts))
