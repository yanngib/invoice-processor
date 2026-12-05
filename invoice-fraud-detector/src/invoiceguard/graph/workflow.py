"""LangGraph workflow.

START ─┬─► identity ─┐
       ├─► bank     ─┼─► decide ─┬─(HOLD)──► investigate ─► finalize ─► END
       └─► billing  ─┘           └─(else)──────────────────► finalize ─► END

* Working memory = graph state. A reducer merges the parallel findings; the SQLite
  checkpointer makes a run resumable after a crash (thread_id = invoice_id).
* Checker nodes never raise: errors / timeouts are recorded and the policy fails closed.
* `decide` is pure policy. `finalize` is the only node that writes (decision, review case,
  payment outbox) — and the outbox itself is guarded by a DB trigger.
"""
from __future__ import annotations

import logging
import operator
import sqlite3
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from dataclasses import dataclass, field
from typing import Annotated, Any, Callable, Optional, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from ..agents.bank import check_bank
from ..agents.billing import check_billing
from ..agents.common import CheckContext, CheckResult
from ..agents.identity import check_identity
from ..agents.investigator import Investigator
from ..memory.readrepo import ReadRepo
from ..memory.store import Store
from ..obs.tracing import span
from ..policy.engine import Policy, decide
from ..schemas import Finding, NormalizedInvoice, Outcome, PolicyDecision

log = logging.getLogger("invoiceguard.graph")

Checker = Callable[[CheckContext], CheckResult]


def merge_findings(a: list[dict], b: list[dict]) -> list[dict]:
    """Reducer: union of findings from parallel agents, de-duplicated on (agent, code, evidence)."""
    seen, out = set(), []
    for f in (a or []) + (b or []):
        k = (f["agent"], f["code"], repr(sorted(f.get("evidence", {}).items())))
        if k not in seen:
            seen.add(k)
            out.append(f)
    return out


def merge_unique(a: list[str], b: list[str]) -> list[str]:
    return sorted(set(a or []) | set(b or []))


def merge_dict(a: dict, b: dict) -> dict:
    return {**(a or {}), **(b or {})}


class State(TypedDict, total=False):
    invoice_id: str
    inv: dict
    vendor_id: Optional[str]
    findings: Annotated[list[dict], merge_findings]
    completed: Annotated[list[str], merge_unique]
    errors: Annotated[list[dict], operator.add]
    checks_run: Annotated[dict, merge_dict]
    decision: dict
    brief: Optional[dict]
    final: dict


@dataclass
class Deps:
    repo: ReadRepo                  # read-only
    store: Store                    # write — used only by `finalize`
    policy: Policy
    investigator: Investigator
    pepper: str
    checkers: dict[str, Checker] = field(default_factory=lambda: {
        "identity": check_identity, "bank": check_bank, "billing": check_billing})
    checker_timeout_s: float = 15.0


_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="checker")


def build_graph(deps: Deps, checkpoint_path: str):
    def make_checker_node(name: str):
        def node(state: State) -> dict:
            inv = NormalizedInvoice.model_validate(state["inv"])
            vendor_id = state.get("vendor_id")
            ctx = CheckContext(inv=inv, invoice_id=state["invoice_id"], vendor=deps.repo.get_vendor(vendor_id),
                               vendor_id=vendor_id, repo=deps.repo, policy=deps.policy, pepper=deps.pepper)
            with span(f"agent.{name}", invoice_id=state["invoice_id"], vendor_id=vendor_id or "") as sp:
                try:
                    res = _POOL.submit(deps.checkers[name], ctx).result(timeout=deps.checker_timeout_s)
                    sp.set_attribute("findings", len(res.findings))
                    return {"findings": [f.model_dump(mode="json") for f in res.findings], "completed": [name],
                            "checks_run": {name: res.checks_run}}
                except FuturesTimeout:
                    err = f"timeout after {deps.checker_timeout_s}s"
                except Exception as e:  # fail-closed: record, do not raise
                    err = f"{type(e).__name__}: {str(e)[:160]}"
                log.error("checker %s failed: %s", name, err)
                sp.set_attribute("error", err)
                return {"errors": [{"agent": name, "error": err}]}
        return node

    def decide_node(state: State) -> dict:
        inv = state["inv"]
        with span("policy.decide", invoice_id=state["invoice_id"]) as sp:
            d = decide(deps.policy, [Finding.model_validate(f) for f in state.get("findings", [])],
                       set(state.get("completed", [])), state.get("errors", []), inv["amount"])
            sp.set_attribute("decision", d.outcome.value)
            sp.set_attribute("rule", d.rule)
            sp.set_attribute("policy_hash", d.policy_hash)
            sp.set_attribute("soft_score", d.soft_score)
        return {"decision": d.model_dump(mode="json")}

    def route(state: State) -> str:
        return "investigate" if state["decision"]["outcome"] == Outcome.hold.value else "finalize"

    def investigate_node(state: State) -> dict:
        d = PolicyDecision.model_validate(state["decision"])
        inv = state["inv"]
        brief = deps.investigator.investigate(d, state["invoice_id"], state.get("vendor_id"), inv["amount"], inv["currency"])
        return {"brief": brief.model_dump(mode="json")}

    def finalize_node(state: State) -> dict:
        iid = state["invoice_id"]
        d = PolicyDecision.model_validate(state["decision"])
        with span("finalize", invoice_id=iid, decision=d.outcome.value):
            first = deps.store.save_decision(iid, d, state.get("brief"))
            if first:
                deps.store.audit.append("policy-gate", "decision", {
                    "outcome": d.outcome.value, "rule": d.rule, "soft_score": d.soft_score,
                    "findings": [f.code for f in d.findings], "errors": d.errors,
                    "brief_source": (state.get("brief") or {}).get("source")}, iid, d.policy_hash)
            released = False
            if d.outcome == Outcome.auto_approve:
                deps.store.set_trust(iid, "policy_cleared")
                released = deps.store.release_payment(iid, "policy-gate")
                if released:
                    deps.store.audit.append("policy-gate", "payment.released", {"authorised_by": "policy-gate"}, iid, d.policy_hash)
            else:
                deps.store.open_review(iid, d.required_approvals, d.bank_changed)
        return {"final": {"outcome": d.outcome.value, "released": released}}

    g = StateGraph(State)
    for name in ("identity", "bank", "billing"):
        g.add_node(name, make_checker_node(name))
        g.add_edge(START, name)
    g.add_node("decide", decide_node)
    g.add_node("investigate", investigate_node)
    g.add_node("finalize", finalize_node)
    g.add_edge(["identity", "bank", "billing"], "decide")
    g.add_conditional_edges("decide", route, {"investigate": "investigate", "finalize": "finalize"})
    g.add_edge("investigate", "finalize")
    g.add_edge("finalize", END)

    conn = sqlite3.connect(checkpoint_path, check_same_thread=False)
    saver = SqliteSaver(conn)
    return g.compile(checkpointer=saver), conn
