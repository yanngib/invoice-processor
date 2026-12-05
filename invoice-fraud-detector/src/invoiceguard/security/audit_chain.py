"""Hash-chained, HMAC-keyed, append-only audit log.

hash_n = HMAC(key, prev_hash | seq | ts | actor | action | invoice_id | policy_hash | canonical(payload))
Payloads are masked before they are written. Tampering (edit, delete, reorder) breaks the chain
and is detected by `verify()`. DB triggers also reject UPDATE/DELETE.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone
from typing import Any

from ..db.database import Database
from .masking import mask_obj

GENESIS = "0" * 64


def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


class AuditLog:
    def __init__(self, db: Database, key: str):
        self.db, self._key = db, key.encode()

    def _hash(self, prev: str, seq: int, ts: str, actor: str, action: str, invoice_id: str | None,
              policy_hash: str | None, payload_json: str) -> str:
        msg = "|".join([prev, str(seq), ts, actor, action, invoice_id or "", policy_hash or "", payload_json])
        return hmac.new(self._key, msg.encode(), hashlib.sha256).hexdigest()

    def append(self, actor: str, action: str, payload: dict[str, Any] | None = None,
               invoice_id: str | None = None, policy_hash: str | None = None) -> int:
        payload_json = _canon(mask_obj(payload or {}))
        ts = datetime.now(timezone.utc).isoformat()
        with self.db.tx() as c:
            last = c.execute("SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
            prev = last["hash"] if last else GENESIS
            seq = (last["seq"] if last else 0) + 1
            h = self._hash(prev, seq, ts, actor, action, invoice_id, policy_hash, payload_json)
            c.execute(
                "INSERT INTO audit_log(seq, ts, actor, action, invoice_id, payload_json, policy_hash, prev_hash, hash) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (seq, ts, actor, action, invoice_id, payload_json, policy_hash, prev, h))
        return seq

    def verify(self) -> dict[str, Any]:
        rows = self.db.query("SELECT * FROM audit_log ORDER BY seq")
        prev, expected_seq = GENESIS, 1
        for r in rows:
            if r["seq"] != expected_seq:
                return {"ok": False, "entries": len(rows), "broken_at": expected_seq, "reason": "missing/reordered entry"}
            if r["prev_hash"] != prev:
                return {"ok": False, "entries": len(rows), "broken_at": r["seq"], "reason": "prev_hash mismatch"}
            h = self._hash(prev, r["seq"], r["ts"], r["actor"], r["action"], r["invoice_id"], r["policy_hash"], r["payload_json"])
            if not hmac.compare_digest(h, r["hash"]):
                return {"ok": False, "entries": len(rows), "broken_at": r["seq"], "reason": "hash mismatch (entry altered)"}
            prev, expected_seq = r["hash"], expected_seq + 1
        return {"ok": True, "entries": len(rows), "head": prev}

    def tail(self, limit: int = 100, invoice_id: str | None = None) -> list[dict[str, Any]]:
        if invoice_id:
            return self.db.query("SELECT * FROM audit_log WHERE invoice_id=? ORDER BY seq DESC LIMIT ?", (invoice_id, limit))
        return self.db.query("SELECT * FROM audit_log ORDER BY seq DESC LIMIT ?", (limit,))
