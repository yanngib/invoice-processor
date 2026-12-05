"""Review desk — a DB state machine enforced by the backend (the UI is just a client).

OPEN ──callback(verified)──► CALLBACK_VERIFIED ──approve × N──► APPROVED ─► payment outbox
  │                                   │
  └────────── reject ─────────────────┴──► REJECTED          confirm_fraud ──► FRAUD_CONFIRMED (+ threat memory)

Rules enforced here:
  * the callback must dial the number recorded at ONBOARDING (never one taken from the invoice);
  * approval needs a verified, recent callback;
  * N distinct approvers (N = 2 for bank changes and for released BLOCKs); an approver may not be
    the person who recorded the callback (policy.review.approver_not_callback_user);
  * invoices hit by the confirmed-fraud list can never be approved;
  * only a human-verified outcome updates trust / semantic / threat memory.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from ..quarantine.identifiers import normalize_phone
from ..security.auth import role_at_least
from ..security.hashing import domain_key
from ..security.masking import mask_phone
from ..services import Services


class ReviewError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


CLOSED = {"APPROVED", "REJECTED", "FRAUD_CONFIRMED"}
NEVER_APPROVE = {"BANK_THREAT_HIT", "ID_THREAT_HIT"}


class ReviewDesk:
    def __init__(self, svc: Services):
        self.svc = svc
        self.db, self.audit, self.store = svc.db, svc.audit, svc.store

    # ------------------------------------------------------------------ helpers
    def _case(self, invoice_id: str) -> tuple[dict, dict, dict]:
        rev = self.db.one("SELECT * FROM reviews WHERE invoice_id=?", (invoice_id,))
        if not rev:
            raise ReviewError(404, "no review case for this invoice (auto-approved or unknown)")
        inv = self.db.one("SELECT * FROM invoices WHERE invoice_id=?", (invoice_id,))
        dec = self.db.one("SELECT * FROM decisions WHERE invoice_id=?", (invoice_id,))
        return rev, inv, dec

    @staticmethod
    def _need(role: str, needed: str) -> None:
        if not role_at_least(role, needed):
            raise ReviewError(403, f"role '{role}' cannot do this (needs '{needed}')")

    def _policy_cfg(self) -> dict[str, Any]:
        return self.svc.policy.cfg("review")

    # ------------------------------------------------------------------ views
    def queue(self, state: str | None = None) -> list[dict[str, Any]]:
        q = ("SELECT r.invoice_id, r.state, r.required_approvals, r.bank_changed, r.opened_at, d.outcome, d.soft_score, "
             "i.vendor_id, i.number, i.amount, i.currency, i.channel FROM reviews r JOIN decisions d USING(invoice_id) "
             "JOIN invoices i USING(invoice_id)")
        rows = self.db.query(q + (" WHERE r.state=?" if state else "") + " ORDER BY r.opened_at DESC", (state,) if state else ())
        return rows

    def case(self, invoice_id: str) -> dict[str, Any]:
        rev, inv, dec = self._case(invoice_id)
        return {
            "review": rev,
            "callbacks": [{**c, "dialed_e164": mask_phone(c["dialed_e164"])} for c in
                          self.db.query("SELECT * FROM callbacks WHERE invoice_id=? ORDER BY id", (invoice_id,))],
            "approvals": self.db.query("SELECT approver, note, at FROM approvals WHERE invoice_id=? ORDER BY id", (invoice_id,)),
        }

    # ------------------------------------------------------------------ actions
    def record_callback(self, invoice_id: str, user: str, role: str, dialed: str, outcome: str, notes: str = "") -> dict:
        self._need(role, "reviewer")
        rev, inv, dec = self._case(invoice_id)
        if rev["state"] in CLOSED:
            raise ReviewError(409, f"case already {rev['state']}")
        if outcome not in ("verified", "failed", "no_answer"):
            raise ReviewError(422, "outcome must be verified|failed|no_answer")
        vendor = self.svc.repo.get_vendor(inv["vendor_id"])
        if not vendor:
            raise ReviewError(409, "vendor has no onboarding profile; escalate to admin")
        dialed_n = normalize_phone(dialed)
        if dialed_n != normalize_phone(vendor.contact_phone):
            self.audit.append(user, "callback.wrong_number", {"dialed": dialed or ""}, invoice_id)
            raise ReviewError(409, "callback must be made to the number recorded at onboarding")
        with self.db.tx() as c:
            c.execute("INSERT INTO callbacks(invoice_id, user, dialed_e164, outcome, notes, at) VALUES (?,?,?,?,?,?)",
                      (invoice_id, user, dialed_n, outcome, notes[:500], datetime.now(timezone.utc).isoformat()))
            c.execute("UPDATE reviews SET state=? WHERE invoice_id=?",
                      ("CALLBACK_VERIFIED" if outcome == "verified" else "OPEN", invoice_id))
        self.audit.append(user, "callback.recorded", {"outcome": outcome, "dialed": dialed_n}, invoice_id)
        return self.case(invoice_id)

    def approve(self, invoice_id: str, user: str, role: str, note: str = "") -> dict:
        self._need(role, "approver")
        rev, inv, dec = self._case(invoice_id)
        if rev["state"] != "CALLBACK_VERIFIED":
            raise ReviewError(409, f"cannot approve in state {rev['state']}: a verified callback is required first")
        codes = {f["code"] for f in json.loads(dec["decision_json"])["findings"]}
        if codes & NEVER_APPROVE:
            raise ReviewError(409, "invoice matches the confirmed-fraud list and cannot be approved")
        cb = self.db.one("SELECT * FROM callbacks WHERE invoice_id=? AND outcome='verified' ORDER BY id DESC LIMIT 1", (invoice_id,))
        cfg = self._policy_cfg()
        age = datetime.now(timezone.utc) - datetime.fromisoformat(cb["at"])
        if age > timedelta(hours=cfg.get("callback_max_age_hours", 72)):
            raise ReviewError(409, "verified callback is too old; repeat it")
        if cfg.get("approver_not_callback_user", True) and cb["user"] == user:
            raise ReviewError(403, "separation of duties: the person who made the callback cannot approve")
        with self.db.tx() as c:
            if c.execute("SELECT 1 FROM approvals WHERE invoice_id=? AND approver=?", (invoice_id, user)).fetchone():
                raise ReviewError(409, "you already approved this invoice; a different approver is required")
            c.execute("INSERT INTO approvals(invoice_id, approver, note, at) VALUES (?,?,?,?)",
                      (invoice_id, user, note[:500], datetime.now(timezone.utc).isoformat()))
            approvers = [r["approver"] for r in c.execute("SELECT approver FROM approvals WHERE invoice_id=?", (invoice_id,)).fetchall()]
            done = len(approvers) >= rev["required_approvals"]
            if done:
                c.execute("UPDATE reviews SET state='APPROVED', closed_at=? WHERE invoice_id=?",
                          (datetime.now(timezone.utc).isoformat(), invoice_id))
                c.execute("UPDATE invoices SET trust='human_verified' WHERE invoice_id=?", (invoice_id,))
                self.store.release_payment(invoice_id, "review:" + ",".join(sorted(approvers)))
        self.audit.append(user, "review.approved" if done else "review.approval_recorded",
                          {"approvals": len(approvers), "required": rev["required_approvals"]}, invoice_id)
        if done:
            self.audit.append("review-desk", "payment.released", {"authorised_by": sorted(approvers)}, invoice_id)
        return self.case(invoice_id)

    def reject(self, invoice_id: str, user: str, role: str, reason: str) -> dict:
        self._need(role, "reviewer")
        rev, _, _ = self._case(invoice_id)
        if rev["state"] in CLOSED:
            raise ReviewError(409, f"case already {rev['state']}")
        with self.db.tx() as c:
            c.execute("UPDATE reviews SET state='REJECTED', closed_at=? WHERE invoice_id=?",
                      (datetime.now(timezone.utc).isoformat(), invoice_id))
            c.execute("UPDATE invoices SET trust='rejected' WHERE invoice_id=?", (invoice_id,))
        self.audit.append(user, "review.rejected", {"reason": reason[:300]}, invoice_id)
        return self.case(invoice_id)

    def confirm_fraud(self, invoice_id: str, user: str, role: str, reason: str) -> dict:
        """Human-verified fraud -> threat memory. Indicators that belong to the genuine vendor
        (a hijacked-but-real WhatsApp number, their real domain/account) are NOT blacklisted."""
        self._need(role, "reviewer")
        rev, inv, _ = self._case(invoice_id)
        if rev["state"] in CLOSED:
            raise ReviewError(409, f"case already {rev['state']}")
        vendor = self.svc.repo.get_vendor(inv["vendor_id"])
        added = []
        vault_hmacs = {e["account_hmac"] for e in self.svc.repo.vault_entries(inv["vendor_id"])} if vendor else set()
        if inv["account_hmac"] and inv["account_hmac"] not in vault_hmacs:
            self.store.add_threat("account", inv["account_hmac"], f"acct …{inv['account_last4']}", invoice_id, user, reason[:200])
            added.append("account")
        known_domains = {domain_key(d) for d in (vendor.domains if vendor else [])}
        if inv["channel"] == "email" and inv["sender_domain"] and domain_key(inv["sender_domain"]) not in known_domains:
            self.store.add_threat("domain", domain_key(inv["sender_domain"]), inv["sender_domain"], invoice_id, user, reason[:200])
            added.append("domain")
        if inv["sender_phone_hmac"]:
            from ..security.hashing import phone_hmac
            known_phones = {phone_hmac(self.svc.settings.account_pepper, p) for p in
                            ([normalize_phone(vendor.contact_phone)] + [normalize_phone(x) for x in vendor.phones]) if p} if vendor else set()
            if inv["sender_phone_hmac"] not in known_phones:
                self.store.add_threat("phone", inv["sender_phone_hmac"], "sender number", invoice_id, user, reason[:200])
                added.append("phone")
        with self.db.tx() as c:
            c.execute("UPDATE reviews SET state='FRAUD_CONFIRMED', closed_at=? WHERE invoice_id=?",
                      (datetime.now(timezone.utc).isoformat(), invoice_id))
            c.execute("UPDATE invoices SET trust='fraud' WHERE invoice_id=?", (invoice_id,))
        self.audit.append(user, "review.fraud_confirmed", {"reason": reason[:300], "threat_added": added}, invoice_id)
        return self.case(invoice_id)

    def adopt_bank_account(self, invoice_id: str, admin: str, role: str) -> dict:
        """Admin-only. After a dual-approved + called-back bank change, the new account becomes the
        vendor's vault account. Agents can never do this (they have no write access)."""
        self._need(role, "admin")
        rev, inv, _ = self._case(invoice_id)
        if rev["state"] != "APPROVED" or not rev["bank_changed"]:
            raise ReviewError(409, "only an APPROVED bank-change case can update the vault")
        norm = json.loads(inv["normalized_json"])
        self.store.add_vault_hmac(inv["vendor_id"], inv["account_hmac"], inv["account_last4"],
                                  norm.get("account_holder") or "", norm.get("account_country"), admin, invoice_id)
        self.store.deactivate_vault_except(inv["vendor_id"], inv["account_hmac"])
        self.audit.append(admin, "vault.account_adopted", {"vendor_id": inv["vendor_id"], "last4": inv["account_last4"]}, invoice_id)
        return {"vendor_id": inv["vendor_id"], "adopted_last4": inv["account_last4"]}
