"""Writable memory store. Used ONLY by: ingest/pipeline finalisation, the review desk, and
onboarding/admin. Checker agents and the investigator never receive this object —
they get a ReadRepo backed by a read-only SQLite connection."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from ..db.database import Database
from ..quarantine.identifiers import normalize_account
from ..schemas import NormalizedInvoice, PolicyDecision, VendorProfile
from ..security.audit_chain import AuditLog
from ..security.hashing import account_hmac, last4, phone_hmac


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class IdempotencyConflict(Exception):
    pass


class Store:
    def __init__(self, db: Database, audit: AuditLog, pepper: str):
        self.db, self.audit, self.pepper = db, audit, pepper

    # ---------------- semantic memory (onboarding / admin only) ------------------------
    def upsert_vendor(self, profile: VendorProfile, by: str) -> None:
        with self.db.tx() as c:
            c.execute("INSERT INTO vendors(vendor_id, profile_json, updated_at, updated_by) VALUES (?,?,?,?) "
                      "ON CONFLICT(vendor_id) DO UPDATE SET profile_json=excluded.profile_json, "
                      "updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                      (profile.vendor_id, profile.model_dump_json(), now(), by))
        self.audit.append(by, "vendor.upsert", {"vendor_id": profile.vendor_id})

    def add_vault_account(self, vendor_id: str, account: str, holder: str, country: str | None,
                          by: str, verified_via: str = "onboarding") -> None:
        norm = normalize_account(account)
        assert norm, "empty account"
        self.add_vault_hmac(vendor_id, account_hmac(self.pepper, norm), last4(norm), holder, country, by, verified_via)

    def add_vault_hmac(self, vendor_id: str, acct_hmac: str, l4: str, holder: str, country: str | None,
                       by: str, verified_via: str) -> None:
        with self.db.tx() as c:
            c.execute("INSERT OR REPLACE INTO bank_vault(vendor_id, account_hmac, last4, holder_name, country, active, "
                      "created_at, created_by, verified_via) VALUES (?,?,?,?,?,1,?,?,?)",
                      (vendor_id, acct_hmac, l4, holder, country, now(), by, verified_via))
        self.audit.append(by, "vault.add", {"vendor_id": vendor_id, "last4": l4, "verified_via": verified_via})

    def deactivate_vault_except(self, vendor_id: str, keep_hmac: str) -> None:
        self.db.execute("UPDATE bank_vault SET active=0 WHERE vendor_id=? AND account_hmac<>?", (vendor_id, keep_hmac))

    def upsert_po(self, po_number: str, vendor_id: str, currency: str, total: float, billed: float = 0.0, status: str = "open") -> None:
        self.db.execute("INSERT OR REPLACE INTO purchase_orders VALUES (?,?,?,?,?,?)",
                        (po_number, vendor_id, currency, total, billed, status))

    # ---------------- threat memory ------------------------------------------------------
    def add_threat(self, kind: str, value_key: str, display: str, invoice_id: str | None, by: str, reason: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO threat_entries VALUES (?,?,?,?,?,?,?)",
                        (kind, value_key, display, invoice_id, by, now(), reason))
        self.audit.append(by, "threat.add", {"kind": kind, "display": display}, invoice_id)

    # ---------------- episodic memory ---------------------------------------------------
    def get_by_idempotency(self, key: str) -> dict[str, Any] | None:
        return self.db.one("SELECT * FROM invoices WHERE idempotency_key=?", (key,))

    def insert_invoice(self, invoice_id: str, n: NormalizedInvoice, payload_hash: str,
                       vendor_id: str | None, trust: str = "unverified") -> None:
        phone_h = phone_hmac(self.pepper, n.sender_phone) if n.sender_phone else None
        try:
            self.db.execute(
                "INSERT INTO invoices(invoice_id, submission_id, idempotency_key, payload_hash, vendor_id, claimed_vendor_id, "
                "channel, number, invoice_date, period_start, period_end, currency, amount, po_number, received_at, account_hmac, "
                "account_last4, sender_domain, sender_phone_hmac, text_signals_json, normalized_json, trust, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (invoice_id, n.submission_id, n.idempotency_key, payload_hash, vendor_id, n.claimed_vendor_id, n.channel,
                 n.number, n.invoice_date.isoformat(), n.period_start.isoformat() if n.period_start else None,
                 n.period_end.isoformat() if n.period_end else None, n.currency, n.amount, n.po_number,
                 n.received_at.isoformat(), n.account_hmac, n.account_last4, n.sender_domain, phone_h,
                 n.text_signals.model_dump_json(), n.model_dump_json(exclude={"sender_phone"}),
                 trust, now()))
        except sqlite3.IntegrityError as e:
            raise IdempotencyConflict(str(e)) from e

    def save_decision(self, invoice_id: str, d: PolicyDecision, brief: dict | None) -> bool:
        """Returns False if a decision already exists (idempotent finalize)."""
        with self.db.tx() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO decisions(invoice_id, outcome, rule, soft_score, policy_version, policy_hash, "
                "decision_json, brief_json, decided_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (invoice_id, d.outcome.value, d.rule, d.soft_score, d.policy_version, d.policy_hash,
                 d.model_dump_json(), json.dumps(brief) if brief else None, now()))
            return cur.rowcount == 1

    def set_trust(self, invoice_id: str, trust: str) -> None:
        self.db.execute("UPDATE invoices SET trust=? WHERE invoice_id=?", (trust, invoice_id))

    def open_review(self, invoice_id: str, required: int, bank_changed: bool) -> None:
        self.db.execute("INSERT OR IGNORE INTO reviews(invoice_id, state, required_approvals, bank_changed, opened_at) "
                        "VALUES (?, 'OPEN', ?, ?, ?)", (invoice_id, required, int(bank_changed), now()))

    def release_payment(self, invoice_id: str, authorised_by: str) -> bool:
        """Insert into the outbox. The DB trigger rejects this unless an AUTO_APPROVE decision
        or an APPROVED review exists. Idempotent on invoice_id."""
        inv = self.db.one("SELECT * FROM invoices WHERE invoice_id=?", (invoice_id,))
        assert inv and inv["vendor_id"] and inv["account_hmac"]
        with self.db.tx() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO payment_outbox(idempotency_key, invoice_id, vendor_id, amount, currency, account_hmac, "
                "authorised_by, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (f"pay:{invoice_id}", invoice_id, inv["vendor_id"], inv["amount"], inv["currency"], inv["account_hmac"],
                 authorised_by, now()))
            return cur.rowcount == 1

    # ---------------- users ----------------------------------------------------------------
    def upsert_user(self, username: str, password_hash: str, role: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO users VALUES (?,?,?)", (username, password_hash, role))
