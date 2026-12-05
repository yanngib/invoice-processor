"""Service container + ingest pipeline entry point."""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any

from .agents.investigator import Investigator
from .db.database import Database
from .graph.workflow import Deps, build_graph
from .memory.readrepo import ReadRepo
from .memory.store import IdempotencyConflict, Store
from .obs.tracing import init_tracing, span
from .policy.engine import Policy, load_policy
from .quarantine.normalize import normalize, payload_hash
from .schemas import InvoiceIn
from .security.audit_chain import AuditLog
from .settings import Settings

log = logging.getLogger("invoiceguard.services")


class PayloadConflict(Exception):
    """Same idempotency key reused with different content (possible tampering/replay)."""


@dataclass
class Services:
    settings: Settings
    db: Database
    audit: AuditLog
    store: Store
    repo: ReadRepo
    policy: Policy
    graph: Any
    deps: Deps
    _cp_conn: Any = None

    def close(self) -> None:
        for closer in (self._cp_conn, self.repo._db._conn, self.db._conn):
            try:
                closer.close()
            except Exception:
                pass

    # ------------------------------------------------------------------ ingest
    def submit(self, inv: InvoiceIn, actor: str = "ingest") -> dict[str, Any]:
        """Idempotent. Returns the decision summary. Replays return the stored decision."""
        n = normalize(inv, self.settings.account_pepper)     # raw_text consumed + dropped here
        ph = payload_hash(inv)
        existing = self.store.get_by_idempotency(n.idempotency_key)
        if existing:
            if existing["payload_hash"] != ph:
                self.audit.append(actor, "ingest.payload_conflict", {"idempotency_key": n.idempotency_key}, existing["invoice_id"])
                raise PayloadConflict(n.idempotency_key)
            self.audit.append(actor, "ingest.replay", {"idempotency_key": n.idempotency_key}, existing["invoice_id"])
            return {**self.result(existing["invoice_id"]), "replayed": True}

        invoice_id = "inv_" + uuid.uuid4().hex[:12]
        vendor_id = self._resolve_vendor(n.claimed_vendor_id, n.vendor_name)
        try:
            self.store.insert_invoice(invoice_id, n, ph, vendor_id)
        except IdempotencyConflict:   # lost a race with a concurrent identical submission
            existing = self.store.get_by_idempotency(n.idempotency_key)
            return {**self.result(existing["invoice_id"]), "replayed": True}
        self.audit.append(actor, "invoice.received", {
            "channel": n.channel, "claimed_vendor": n.claimed_vendor_id, "resolved_vendor": vendor_id,
            "number": n.number, "amount": n.amount, "currency": n.currency,
            "text_signals": n.text_signals.model_dump(), "account_last4": n.account_last4}, invoice_id,
            self.policy.hash)
        self._run(invoice_id, n.model_dump(mode="json"), vendor_id)
        return {**self.result(invoice_id), "replayed": False}

    def _resolve_vendor(self, claimed_id: str | None, name: str | None) -> str | None:
        """The vendor id in the invoice is a CLAIM. We only accept it if it exists in semantic memory."""
        if claimed_id and self.repo.get_vendor(claimed_id):
            return claimed_id
        return self.repo.find_vendor_by_name(name)

    def _run(self, invoice_id: str, inv_dict: dict | None, vendor_id: str | None) -> None:
        cfg = {"configurable": {"thread_id": invoice_id}}
        with span("invoice.pipeline", invoice_id=invoice_id, vendor_id=vendor_id or ""):
            if inv_dict is None:
                self.graph.invoke(None, cfg)        # resume from checkpoint
            else:
                self.graph.invoke({"invoice_id": invoice_id, "inv": inv_dict, "vendor_id": vendor_id,
                                   "findings": [], "completed": [], "errors": [], "checks_run": {}}, cfg)

    def resume_incomplete(self) -> list[str]:
        """Crash recovery: re-run any invoice that was ingested but has no decision yet."""
        rows = self.db.query("SELECT i.invoice_id, i.normalized_json, i.vendor_id FROM invoices i "
                             "LEFT JOIN decisions d USING(invoice_id) WHERE d.invoice_id IS NULL AND i.trust='unverified'")
        done = []
        for r in rows:
            try:
                snap = self.graph.get_state({"configurable": {"thread_id": r["invoice_id"]}})
                if snap and snap.values:
                    self._run(r["invoice_id"], None, r["vendor_id"])
                else:
                    # No checkpoint: re-run from the stored record. Evidence that was not persisted
                    # (e.g. sender phone) becomes UNKNOWN, which the policy turns into HOLD (fail-closed).
                    self.audit.append("system", "resume.from_record", {}, r["invoice_id"])
                    self._run(r["invoice_id"], json.loads(r["normalized_json"]), r["vendor_id"])
                done.append(r["invoice_id"])
            except Exception:
                log.exception("resume failed for %s", r["invoice_id"])
        return done

    # ------------------------------------------------------------------ views
    def result(self, invoice_id: str) -> dict[str, Any]:
        inv = self.db.one("SELECT * FROM invoices WHERE invoice_id=?", (invoice_id,))
        dec = self.db.one("SELECT * FROM decisions WHERE invoice_id=?", (invoice_id,))
        rev = self.db.one("SELECT * FROM reviews WHERE invoice_id=?", (invoice_id,))
        out: dict[str, Any] = {"invoice_id": invoice_id, "status": "PROCESSING"}
        if inv:
            out.update(vendor_id=inv["vendor_id"], trust=inv["trust"], number=inv["number"],
                       amount=inv["amount"], currency=inv["currency"])
        if dec:
            d = json.loads(dec["decision_json"])
            out.update(status=dec["outcome"], rule=dec["rule"], reasons=d["reasons"], soft_score=dec["soft_score"],
                       finding_codes=[f["code"] for f in d["findings"]], policy_hash=dec["policy_hash"])
        if rev:
            out["review_state"] = rev["state"]
        paid = self.db.one("SELECT status FROM payment_outbox WHERE invoice_id=?", (invoice_id,))
        out["payment"] = paid["status"] if paid else None
        return out


def build_services(settings: Settings | None = None, *, checkers: dict | None = None, investigator_client: Any = None) -> Services:
    s = settings or Settings()
    s.validate_for_env()
    db = Database(s.db_path)
    init_tracing(db, s.otlp_endpoint)
    audit = AuditLog(db, s.audit_key)
    store = Store(db, audit, s.account_pepper)
    repo = ReadRepo(db.readonly())
    policy = load_policy(s.policy_path)
    deps = Deps(repo=repo, store=store, policy=policy, investigator=Investigator(repo, s, investigator_client),
                pepper=s.account_pepper)
    if checkers:
        deps.checkers.update(checkers)
    graph, cp_conn = build_graph(deps, s.checkpoint_path)
    return Services(settings=s, db=db, audit=audit, store=store, repo=repo, policy=policy, graph=graph, deps=deps,
                    _cp_conn=cp_conn)
