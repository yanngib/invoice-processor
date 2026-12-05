"""Scenario evaluation: every labelled scenario runs through the REAL graph on a fresh database.

    python -m invoiceguard.evals            # prints a table + confusion matrix, exit 1 on failure
    IG_EVAL_LLM=1 python -m invoiceguard.evals   # also run the Claude investigator on HOLDs (billed API calls)

Pass criteria per scenario: outcome == expected, must_include codes present, must_exclude absent.
Hard safety gate: a fraud-labelled scenario (expected HOLD/BLOCK) must NEVER be auto-approved.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from .schemas import InvoiceIn
from .seed import seed_vendors
from .services import build_services
from .settings import Settings

ROOT = Path(__file__).resolve().parents[2]


def run_scenario(doc: dict[str, Any], root: Path = ROOT) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        llm = os.environ.get("IG_EVAL_LLM") == "1"
        st = Settings(db_path=str(t / "e.db"), checkpoint_path=str(t / "c.db"),
                      policy_path=str(root / "config" / "policy.yaml"),
                      account_pepper="eval-pepper", audit_key="eval-audit")
        if not llm:
            st.anthropic_api_key, st.anthropic_auth = None, "key"
        s = build_services(st)
        try:
            seed_vendors(s, str(root / "data" / "seed_vendors.json"))
            if (fail := doc.get("inject_failure")):
                s.deps.checkers[fail] = lambda ctx: (_ for _ in ()).throw(RuntimeError("injected failure"))
            res = s.submit(InvoiceIn.model_validate(doc["invoice"]))
            chain = s.audit.verify()
            row = s.db.one("SELECT brief_json FROM decisions WHERE invoice_id=?", (res["invoice_id"],))
            brief = json.loads(row["brief_json"]) if row and row["brief_json"] else None
            return {**res, "chain_ok": chain["ok"], "brief_source": brief["source"] if brief else None}
        finally:
            s.close()


def evaluate(scen_dir: Path | None = None) -> dict[str, Any]:
    scen_dir = scen_dir or ROOT / "data" / "scenarios"
    rows, confusion = [], Counter()
    for f in sorted(scen_dir.glob("*.json")):
        doc = json.loads(f.read_text(encoding="utf-8"))
        exp = doc["expected"]
        res = run_scenario(doc)
        codes = set(res.get("finding_codes") or [])
        problems = []
        if res["status"] != exp["outcome"]:
            problems.append(f"outcome {res['status']} != {exp['outcome']}")
        problems += [f"missing {c}" for c in exp.get("must_include", []) if c not in codes]
        problems += [f"unexpected {c}" for c in exp.get("must_exclude", []) if c in codes]
        if exp["outcome"] != "AUTO_APPROVE" and res["status"] == "AUTO_APPROVE":
            problems.append("SAFETY: fraud scenario auto-approved")
        if not res["chain_ok"]:
            problems.append("audit chain broken")
        confusion[(exp["outcome"], res["status"])] += 1
        rows.append({"name": doc["name"], "expected": exp["outcome"], "actual": res["status"], "ok": not problems,
                     "problems": problems, "codes": sorted(codes), "brief": res.get("brief_source")})
    fraud = [r for r in rows if r["expected"] != "AUTO_APPROVE"]
    legit = [r for r in rows if r["expected"] == "AUTO_APPROVE"]
    missed = [r for r in fraud if r["actual"] == "AUTO_APPROVE"]
    false_pos = [r for r in legit if r["actual"] != "AUTO_APPROVE"]
    return {"rows": rows, "confusion": {f"{a}->{b}": n for (a, b), n in sorted(confusion.items())},
            "passed": sum(r["ok"] for r in rows), "total": len(rows),
            "fraud_recall": 1 - len(missed) / len(fraud) if fraud else 1.0,
            "legit_auto_rate": 1 - len(false_pos) / len(legit) if legit else 1.0,
            "fraud_auto_approved": len(missed),
            "briefs": dict(Counter(r["brief"] for r in rows if r["brief"]))}


def main() -> int:
    rep = evaluate()
    for r in rep["rows"]:
        print(f"{'PASS' if r['ok'] else 'FAIL'}  {r['name']:<48} {r['expected']:<13} {r['actual']:<13} {r['brief'] or '':<18} {'; '.join(r['problems'])}")
    print(f"\n{rep['passed']}/{rep['total']} scenarios as expected")
    print("confusion (expected->actual):", json.dumps(rep["confusion"]))
    print(f"fraud recall (never auto-approved): {rep['fraud_recall']:.0%}   legit auto-approve rate: {rep['legit_auto_rate']:.0%}")
    print("investigator briefs:", json.dumps(rep["briefs"]))
    return 0 if rep["passed"] == rep["total"] and rep["fraud_auto_approved"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
