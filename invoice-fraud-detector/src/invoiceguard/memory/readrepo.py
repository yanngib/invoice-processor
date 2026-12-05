"""Read-only memory access for checkers and the investigator.

Holds only a ReadOnlyDB, so these components physically cannot write, and cannot
poison semantic / threat / episodic memory.
"""
from __future__ import annotations

import json
import statistics
from datetime import datetime, timedelta
from typing import Any

from ..db.database import ReadOnlyDB
from ..schemas import VendorProfile

TRUSTED = ("human_verified", "policy_cleared")


class ReadRepo:
    def __init__(self, db: ReadOnlyDB):
        self._db = db

    # ---- semantic ---------------------------------------------------------------
    def get_vendor(self, vendor_id: str | None) -> VendorProfile | None:
        if not vendor_id:
            return None
        row = self._db.one("SELECT profile_json FROM vendors WHERE vendor_id=?", (vendor_id,))
        return VendorProfile.model_validate_json(row["profile_json"]) if row else None

    def find_vendor_by_name(self, name: str | None) -> str | None:
        if not name:
            return None
        n = name.strip().lower()
        for r in self._db.query("SELECT vendor_id, profile_json FROM vendors"):
            if json.loads(r["profile_json"]).get("legal_name", "").strip().lower() == n:
                return r["vendor_id"]
        return None

    def vault_entries(self, vendor_id: str) -> list[dict[str, Any]]:
        return self._db.query("SELECT * FROM bank_vault WHERE vendor_id=? AND active=1", (vendor_id,))

    def vault_owners(self, account_hmac: str) -> list[str]:
        return [r["vendor_id"] for r in self._db.query(
            "SELECT vendor_id FROM bank_vault WHERE account_hmac=? AND active=1", (account_hmac,))]

    def open_pos(self, vendor_id: str) -> list[dict[str, Any]]:
        return self._db.query("SELECT * FROM purchase_orders WHERE vendor_id=? AND status='open'", (vendor_id,))

    def get_po(self, po_number: str) -> dict[str, Any] | None:
        return self._db.one("SELECT * FROM purchase_orders WHERE po_number=?", (po_number,))

    # ---- threat -----------------------------------------------------------------
    def threat(self, kind: str, key: str | None) -> dict[str, Any] | None:
        if not key:
            return None
        return self._db.one("SELECT * FROM threat_entries WHERE kind=? AND value_key=?", (kind, key))

    # ---- episodic ---------------------------------------------------------------
    def trusted_invoices(self, vendor_id: str, exclude_id: str) -> list[dict[str, Any]]:
        q = ",".join("?" * len(TRUSTED))
        return self._db.query(
            f"SELECT * FROM invoices WHERE vendor_id=? AND invoice_id<>? AND trust IN ({q}) ORDER BY received_at",
            (vendor_id, exclude_id, *TRUSTED))

    def invoices_with_number(self, vendor_id: str, number: str, exclude_id: str) -> list[dict[str, Any]]:
        return self._db.query(
            "SELECT * FROM invoices WHERE vendor_id=? AND lower(number)=lower(?) AND invoice_id<>? "
            "AND trust NOT IN ('rejected')", (vendor_id, number, exclude_id))

    def near_duplicates(self, vendor_id: str, amount: float, period_end: str | None, exclude_id: str) -> list[dict[str, Any]]:
        if not period_end:
            return []
        return self._db.query(
            "SELECT * FROM invoices WHERE vendor_id=? AND invoice_id<>? AND amount=? AND period_end=? "
            "AND trust NOT IN ('rejected')", (vendor_id, exclude_id, amount, period_end))

    def trusted_for_period(self, vendor_id: str, period_end: str, exclude_id: str) -> list[dict[str, Any]]:
        q = ",".join("?" * len(TRUSTED))
        return self._db.query(
            f"SELECT * FROM invoices WHERE vendor_id=? AND invoice_id<>? AND period_end=? AND trust IN ({q})",
            (vendor_id, exclude_id, period_end, *TRUSTED))

    def recent_invoices(self, vendor_id: str, since: datetime, exclude_id: str) -> list[dict[str, Any]]:
        return self._db.query(
            "SELECT invoice_id, received_at, amount FROM invoices WHERE vendor_id=? AND invoice_id<>? AND received_at>=?",
            (vendor_id, exclude_id, since.isoformat()))

    def recent_flagged(self, vendor_id: str, since: datetime, exclude_id: str) -> int:
        row = self._db.one(
            "SELECT COUNT(*) AS n FROM decisions d JOIN invoices i USING(invoice_id) "
            "WHERE i.vendor_id=? AND d.invoice_id<>? AND d.outcome IN ('HOLD','BLOCK') AND d.decided_at>=? "
            "AND i.trust NOT IN ('human_verified')", (vendor_id, exclude_id, since.isoformat()))
        return int(row["n"]) if row else 0

    def amount_baseline(self, vendor_id: str, exclude_id: str) -> dict[str, float] | None:
        """Robust baseline (median / MAD) from TRUSTED invoices only. Unreviewed holds are excluded."""
        amts = [r["amount"] for r in self.trusted_invoices(vendor_id, exclude_id)]
        if not amts:
            return None
        med = statistics.median(amts)
        mad = statistics.median([abs(a - med) for a in amts])
        return {"n": len(amts), "median": med, "mad": mad}

    def invoice_history(self, vendor_id: str, limit: int = 12) -> list[dict[str, Any]]:
        rows = self._db.query(
            "SELECT i.number, i.invoice_date, i.amount, i.currency, i.trust, i.channel, d.outcome "
            "FROM invoices i LEFT JOIN decisions d USING(invoice_id) WHERE i.vendor_id=? "
            "ORDER BY i.received_at DESC LIMIT ?", (vendor_id, limit))
        return rows

    def similar_cases(self, codes: set[str], exclude_id: str, limit: int = 3) -> list[dict[str, Any]]:
        """Similar-case retrieval over structured finding codes (Jaccard). Never touches raw text."""
        out = []
        for r in self._db.query(
                "SELECT d.invoice_id, d.outcome, d.decision_json, i.trust FROM decisions d JOIN invoices i USING(invoice_id) "
                "WHERE d.invoice_id<>? AND d.outcome IN ('HOLD','BLOCK') ORDER BY d.decided_at DESC LIMIT 500",
                (exclude_id,)):
            other = {f["code"] for f in json.loads(r["decision_json"]).get("findings", [])}
            if not other or not codes:
                continue
            j = len(codes & other) / len(codes | other)
            if j >= 0.4:
                out.append({"invoice_id": r["invoice_id"], "outcome": r["outcome"], "trust": r["trust"],
                            "similarity": round(j, 2), "shared_codes": sorted(codes & other)})
        return sorted(out, key=lambda x: -x["similarity"])[:limit]
