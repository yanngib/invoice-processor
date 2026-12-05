"""FastAPI adapter. The API process is the single DB writer; the Streamlit console talks only to this.

Auth model
  * /ingest/invoices : machine HMAC signature (X-Timestamp + X-Signature) OR a bearer token with role >= reviewer
                       (used by the inbound simulator). Idempotency via submission_id / Idempotency-Key.
  * everything else  : bearer token (HMAC-signed, expiring). Roles enforced server-side:
                       viewer < reviewer < approver < admin.
"""
from __future__ import annotations

import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, ValidationError

from ..obs.logging import setup_logging
from ..review.desk import ReviewDesk, ReviewError
from ..schemas import InvoiceIn
from ..security.auth import (RateLimiter, issue_token, role_at_least, verify_ingest, verify_password, verify_token)
from ..security.masking import mask_obj
from ..seed import seed_users, seed_vendors
from ..services import PayloadConflict, Services, build_services
from ..settings import Settings

log = logging.getLogger("invoiceguard.api")


class LoginIn(BaseModel):
    username: str
    password: str


class CallbackIn(BaseModel):
    dialed: str
    outcome: str
    notes: str = ""


class NoteIn(BaseModel):
    note: str = ""


class ReasonIn(BaseModel):
    reason: str


class User(BaseModel):
    username: str
    role: str


def create_app(services: Services | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if services is None:
            setup_logging()
            svc = build_services(Settings())
            if os.environ.get("IG_SEED_ON_START", "0") == "1":
                if not svc.db.one("SELECT 1 AS x FROM vendors LIMIT 1"):
                    seed_vendors(svc, os.environ.get("IG_SEED_PATH", "data/seed_vendors.json"))
                seed_users(svc)
            app.state.svc = svc
        else:
            app.state.svc = services
        app.state.desk = ReviewDesk(app.state.svc)
        app.state.limiter = RateLimiter(app.state.svc.settings.rate_limit_per_min)
        resumed = app.state.svc.resume_incomplete()
        if resumed:
            log.warning("resumed %d incomplete invoices after restart", len(resumed))
        yield

    app = FastAPI(title="InvoiceGuard", version="0.1.0", lifespan=lifespan)
    # tests that pass services in use TestClient without lifespan context; make state available eagerly
    if services is not None:
        app.state.svc = services
        app.state.desk = ReviewDesk(services)
        app.state.limiter = RateLimiter(services.settings.rate_limit_per_min)

    # ------------------------------------------------------------------ deps
    def svc_dep(request: Request) -> Services:
        return request.app.state.svc

    def desk_dep(request: Request) -> ReviewDesk:
        return request.app.state.desk

    def current_user(request: Request, authorization: str | None = Header(default=None)) -> User:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(401, "missing bearer token")
        data = verify_token(request.app.state.svc.settings.token_key, authorization[7:])
        if not data:
            raise HTTPException(401, "invalid or expired token")
        if not request.app.state.limiter.allow("u:" + data["username"]):
            raise HTTPException(429, "rate limit exceeded")
        return User(**data)

    def need(role: str):
        def dep(user: User = Depends(current_user)) -> User:
            if not role_at_least(user.role, role):
                raise HTTPException(403, f"requires role '{role}'")
            return user
        return dep

    def review_call(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except ReviewError as e:
            raise HTTPException(e.status, e.message)

    # ------------------------------------------------------------------ public
    @app.get("/healthz")
    def healthz(svc: Services = Depends(svc_dep)) -> dict:
        return {"ok": True, "policy_version": svc.policy.version, "policy_hash": svc.policy.hash[:12],
                "llm": "enabled" if svc.settings.anthropic_api_key else "template-fallback"}

    @app.post("/auth/login")
    def login(body: LoginIn, request: Request, svc: Services = Depends(svc_dep)) -> dict:
        ip = request.client.host if request.client else "?"
        if not request.app.state.limiter.allow("login:" + ip):
            raise HTTPException(429, "rate limit exceeded")
        row = svc.db.one("SELECT * FROM users WHERE username=?", (body.username,))
        if not row or not verify_password(body.password, row["password_hash"]):
            svc.audit.append(body.username[:40], "auth.failed", {})
            raise HTTPException(401, "invalid credentials")
        return {"token": issue_token(svc.settings.token_key, row["username"], row["role"], svc.settings.session_ttl_s),
                "role": row["role"], "username": row["username"]}

    # ------------------------------------------------------------------ ingest
    @app.post("/ingest/invoices")
    async def ingest(request: Request, svc: Services = Depends(svc_dep),
                     x_timestamp: str | None = Header(default=None), x_signature: str | None = Header(default=None),
                     authorization: str | None = Header(default=None),
                     idempotency_key: str | None = Header(default=None)) -> dict:
        body = await request.body()
        actor = None
        if x_signature and x_timestamp:
            if not verify_ingest(svc.settings.ingest_secret, x_timestamp, body, x_signature):
                raise HTTPException(401, "bad signature")
            actor = "ingest:machine"
        elif authorization:
            u = current_user(request, authorization)
            if not role_at_least(u.role, "reviewer"):
                raise HTTPException(403, "requires role 'reviewer' (simulator)")
            actor = f"simulator:{u.username}"
        else:
            raise HTTPException(401, "signature or bearer token required")
        if not request.app.state.limiter.allow("ingest"):
            raise HTTPException(429, "rate limit exceeded")
        try:
            inv = InvoiceIn.model_validate_json(body)
        except ValidationError as e:
            raise HTTPException(422, json.loads(e.json(include_input=False)))
        if idempotency_key:
            inv.idempotency_key = idempotency_key
        try:
            return svc.submit(inv, actor=actor)
        except PayloadConflict:
            raise HTTPException(409, "idempotency key reused with different content")

    # ------------------------------------------------------------------ read views
    @app.get("/invoices")
    def invoices(status: str | None = None, limit: int = 100, svc: Services = Depends(svc_dep),
                 _: User = Depends(need("viewer"))) -> list[dict]:
        q = ("SELECT i.invoice_id, i.vendor_id, i.claimed_vendor_id, i.channel, i.number, i.amount, i.currency, i.received_at, "
             "i.trust, d.outcome, d.rule, d.soft_score, r.state AS review_state, o.status AS payment "
             "FROM invoices i LEFT JOIN decisions d USING(invoice_id) LEFT JOIN reviews r USING(invoice_id) "
             "LEFT JOIN payment_outbox o USING(invoice_id) WHERE i.invoice_id NOT LIKE 'hist_%'")
        params: list[Any] = []
        if status:
            q += " AND d.outcome=?"
            params.append(status)
        q += " ORDER BY i.created_at DESC LIMIT ?"
        params.append(min(limit, 500))
        return svc.db.query(q, tuple(params))

    @app.get("/invoices/{invoice_id}")
    def invoice_detail(invoice_id: str, svc: Services = Depends(svc_dep), _: User = Depends(need("viewer"))) -> dict:
        inv = svc.db.one("SELECT * FROM invoices WHERE invoice_id=?", (invoice_id,))
        if not inv:
            raise HTTPException(404, "unknown invoice")
        dec = svc.db.one("SELECT * FROM decisions WHERE invoice_id=?", (invoice_id,))
        norm = mask_obj(json.loads(inv["normalized_json"]))
        for k in ("account_hmac", "sender_phone"):
            norm.pop(k, None)
        out: dict[str, Any] = {"invoice": {k: inv[k] for k in ("invoice_id", "vendor_id", "claimed_vendor_id", "channel", "number",
                                                              "amount", "currency", "received_at", "trust", "account_last4",
                                                              "sender_domain", "period_start", "period_end", "po_number")},
                               "normalized": norm, "decision": None, "brief": None, "review": None}
        if dec:
            out["decision"] = mask_obj(json.loads(dec["decision_json"]))
            out["brief"] = json.loads(dec["brief_json"]) if dec["brief_json"] else None   # callback number is needed by reviewers
        out["review"] = svc.db.one("SELECT * FROM reviews WHERE invoice_id=?", (invoice_id,))
        out["payment"] = svc.db.one("SELECT status, authorised_by, created_at FROM payment_outbox WHERE invoice_id=?", (invoice_id,))
        out["audit"] = [{k: r[k] for k in ("seq", "ts", "actor", "action", "payload_json")} for r in svc.audit.tail(50, invoice_id)]
        out["spans"] = [{k: r[k] for k in ("name", "start_ns", "end_ns", "status", "attrs_json", "span_id", "parent_id")}
                        for r in svc.db.query("SELECT * FROM spans WHERE invoice_id=? ORDER BY start_ns", (invoice_id,))]
        return out

    @app.get("/vendors")
    def vendors(svc: Services = Depends(svc_dep), _: User = Depends(need("viewer"))) -> list[dict]:
        return [json.loads(r["profile_json"]) | {"updated_at": r["updated_at"]} for r in svc.db.query("SELECT * FROM vendors ORDER BY vendor_id")]

    @app.get("/vendors/{vendor_id}")
    def vendor(vendor_id: str, svc: Services = Depends(svc_dep), _: User = Depends(need("viewer"))) -> dict:
        v = svc.repo.get_vendor(vendor_id)
        if not v:
            raise HTTPException(404, "unknown vendor")
        prof = v.model_dump()
        prof["contact_phone"] = mask_obj({"phone": prof["contact_phone"]})["phone"]
        prof["phones"] = [mask_obj({"phone": p})["phone"] for p in prof["phones"]]
        return {"profile": prof,
                "vault": [{"last4": e["last4"], "holder": e["holder_name"], "country": e["country"], "verified_via": e["verified_via"],
                           "since": e["created_at"]} for e in svc.repo.vault_entries(vendor_id)],
                "open_pos": svc.repo.open_pos(vendor_id), "history": svc.repo.invoice_history(vendor_id, 12),
                "baseline": svc.repo.amount_baseline(vendor_id, "")}

    # ------------------------------------------------------------------ review desk
    @app.get("/reviews")
    def reviews(state: str | None = None, desk: ReviewDesk = Depends(desk_dep), _: User = Depends(need("viewer"))) -> list[dict]:
        return desk.queue(state)

    @app.get("/reviews/{invoice_id}")
    def review_case(invoice_id: str, desk: ReviewDesk = Depends(desk_dep), _: User = Depends(need("viewer"))) -> dict:
        return review_call(desk.case, invoice_id)

    @app.post("/reviews/{invoice_id}/callback")
    def callback(invoice_id: str, body: CallbackIn, desk: ReviewDesk = Depends(desk_dep), u: User = Depends(need("reviewer"))) -> dict:
        return review_call(desk.record_callback, invoice_id, u.username, u.role, body.dialed, body.outcome, body.notes)

    @app.post("/reviews/{invoice_id}/approve")
    def approve(invoice_id: str, body: NoteIn, desk: ReviewDesk = Depends(desk_dep), u: User = Depends(need("approver"))) -> dict:
        return review_call(desk.approve, invoice_id, u.username, u.role, body.note)

    @app.post("/reviews/{invoice_id}/reject")
    def reject(invoice_id: str, body: ReasonIn, desk: ReviewDesk = Depends(desk_dep), u: User = Depends(need("reviewer"))) -> dict:
        return review_call(desk.reject, invoice_id, u.username, u.role, body.reason)

    @app.post("/reviews/{invoice_id}/fraud")
    def fraud(invoice_id: str, body: ReasonIn, desk: ReviewDesk = Depends(desk_dep), u: User = Depends(need("reviewer"))) -> dict:
        return review_call(desk.confirm_fraud, invoice_id, u.username, u.role, body.reason)

    @app.post("/reviews/{invoice_id}/adopt-bank")
    def adopt(invoice_id: str, desk: ReviewDesk = Depends(desk_dep), u: User = Depends(need("admin"))) -> dict:
        return review_call(desk.adopt_bank_account, invoice_id, u.username, u.role)

    # ------------------------------------------------------------------ security / observability
    @app.get("/security/audit/verify")
    def audit_verify(svc: Services = Depends(svc_dep), _: User = Depends(need("viewer"))) -> dict:
        return svc.audit.verify()

    @app.get("/security/audit")
    def audit_tail(limit: int = 100, svc: Services = Depends(svc_dep), _: User = Depends(need("viewer"))) -> list[dict]:
        return [{k: r[k] for k in ("seq", "ts", "actor", "action", "invoice_id", "payload_json", "hash")} for r in svc.audit.tail(min(limit, 500))]

    @app.get("/security/threats")
    def threats(svc: Services = Depends(svc_dep), _: User = Depends(need("viewer"))) -> list[dict]:
        return svc.db.query("SELECT kind, display, invoice_id, added_by, added_at, reason FROM threat_entries ORDER BY added_at DESC")

    @app.get("/security/metrics")
    def metrics(svc: Services = Depends(svc_dep), _: User = Depends(need("viewer"))) -> dict:
        db = svc.db
        outcomes = {r["outcome"]: r["n"] for r in db.query("SELECT outcome, COUNT(*) n FROM decisions GROUP BY outcome")}
        codes: dict[str, int] = {}
        for r in db.query("SELECT decision_json FROM decisions"):
            for f in json.loads(r["decision_json"])["findings"]:
                codes[f["code"]] = codes.get(f["code"], 0) + 1
        briefs = {"llm": 0, "template": 0, "template_fallback": 0}
        for r in db.query("SELECT brief_json FROM decisions WHERE brief_json IS NOT NULL"):
            briefs[json.loads(r["brief_json"])["source"]] = briefs.get(json.loads(r["brief_json"])["source"], 0) + 1
        open_age = db.one("SELECT MAX((julianday('now') - julianday(opened_at)) * 24) AS h FROM reviews WHERE state IN ('OPEN','CALLBACK_VERIFIED')")
        span_stats = db.query("SELECT name, COUNT(*) n, AVG((end_ns-start_ns)/1e6) AS avg_ms, "
                              "SUM(status='ERROR') AS errors FROM spans GROUP BY name ORDER BY n DESC")
        return {"decisions": outcomes, "flag_frequency": dict(sorted(codes.items(), key=lambda kv: -kv[1])),
                "briefs": briefs, "oldest_open_hold_hours": round(open_age["h"] or 0, 2) if open_age else 0,
                "outbox": db.one("SELECT COUNT(*) n FROM payment_outbox")["n"], "spans": span_stats,
                "policy": {"version": svc.policy.version, "hash": svc.policy.hash}}

    # ------------------------------------------------------------------ simulator helpers
    @app.get("/simulator/scenarios")
    def scenarios(_: User = Depends(need("reviewer"))) -> list[dict]:
        d = Path(os.environ.get("IG_SCENARIO_DIR", "data/scenarios"))
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(d.glob("*.json"))] if d.exists() else []

    return app


app = None


def get_app() -> FastAPI:  # uvicorn factory: invoiceguard.api.main:get_app --factory
    return create_app()
