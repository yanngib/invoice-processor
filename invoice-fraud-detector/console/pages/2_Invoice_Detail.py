import json

import pandas as pd
import streamlit as st

from common import OUTCOME_ICON, SEV_ICON, api, invoice_picker, require_login

st.set_page_config(page_title="Invoice detail", page_icon="🔎", layout="wide")
require_login()
st.title("🔎 Invoice detail")
iid = invoice_picker()
if not iid:
    st.stop()
d = api("GET", f"/invoices/{iid}")
if not d:
    st.stop()

inv, dec = d["invoice"], d["decision"]
left, right = st.columns([2, 1])
with left:
    if dec:
        st.subheader(f"{OUTCOME_ICON[dec['outcome']]} {dec['outcome']} — rule `{dec['rule']}`")
        for r in dec["reasons"]:
            st.write("•", r)
    else:
        st.warning("Still processing")
with right:
    st.metric("Amount", f"{inv['amount']:,.2f} {inv['currency']}")
    st.write(f"**Vendor (resolved):** {inv['vendor_id'] or '⚠ unresolved'}  \n**Claimed:** {inv['claimed_vendor_id']}  \n"
             f"**Channel:** {inv['channel']}  \n**Trust level:** `{inv['trust']}`  \n**Account:** …{inv['account_last4']}")
    if d["payment"]:
        st.success(f"Payment outbox: {d['payment']['status']} (authorised by {d['payment']['authorised_by']})")
    else:
        st.info("No payment released")

if dec:
    st.subheader("Findings")
    st.caption(f"soft score {dec['soft_score']} · hard {dec['hard_count']} · critical {dec['critical_count']} · unknown {dec['unknown_count']} · "
               f"policy {dec['policy_version']} (`{dec['policy_hash'][:12]}`) · required approvals {dec['required_approvals']}")
    if dec["errors"]:
        st.error(f"Checker errors (fail-closed): {dec['errors']}")
    if dec["findings"]:
        df = pd.DataFrame([{"": SEV_ICON.get(f["severity"]), "code": f["code"], "agent": f["agent"], "severity": f["severity"],
                            "status": f["status"], "weight": f["weight"], "message": f["message"], "evidence": json.dumps(f["evidence"])}
                           for f in dec["findings"]])
        st.dataframe(df, use_container_width=True, hide_index=True)
    else:
        st.success("No findings — every check passed.")

norm = d.get("normalized") or {}
if norm.get("supplier") or norm.get("customer") or norm.get("line_items") or norm.get("total"):
    st.subheader("Invoice details (as extracted)")
    c1, c2, c3 = st.columns(3)
    for col, title, party in ((c1, "Supplier", norm.get("supplier")), (c2, "Customer", norm.get("customer"))):
        with col:
            st.markdown(f"**{title}**")
            if party:
                st.write("  \n".join(x for x in (party.get("name"), party.get("address"),
                                                 f"Tax id: {party['tax_id']}" if party.get("tax_id") else None) if x))
            else:
                st.write("—")
    with c3:
        st.markdown("**Dates**")
        st.write(f"Invoice: {norm.get('invoice_date') or '—'}  \nDue: {norm.get('due_date') or '—'}")
    if norm.get("line_items"):
        st.dataframe(pd.DataFrame(norm["line_items"]), use_container_width=True, hide_index=True)
    rows = [(k.replace("_", " ").capitalize(), norm.get(k)) for k in ("subtotal", "discount", "shipping", "fees", "tax", "total")]
    st.write(" · ".join(f"{k}: **{v}**" for k, v in rows if v is not None) + f"  ({norm.get('currency')})")
    if norm.get("tax_breakdown"):
        st.caption("Tax: " + "; ".join(f"{t.get('rate')}% on {t.get('base') or '?'} = {t.get('amount')}" for t in norm["tax_breakdown"]))

with st.expander("Normalized invoice (masked, raw text quarantined)"):
    st.json(d["normalized"])

st.subheader("Decision trace (OpenTelemetry spans)")
if d["spans"]:
    t0 = min(s["start_ns"] for s in d["spans"])
    st.dataframe(pd.DataFrame([{"span": s["name"], "start_ms": round((s["start_ns"] - t0) / 1e6, 1),
                                "duration_ms": round((s["end_ns"] - s["start_ns"]) / 1e6, 1), "status": s["status"],
                                "attributes": s["attrs_json"]} for s in d["spans"]]), use_container_width=True, hide_index=True)
st.subheader("Audit trail")
st.dataframe(pd.DataFrame(d["audit"]), use_container_width=True, hide_index=True)
