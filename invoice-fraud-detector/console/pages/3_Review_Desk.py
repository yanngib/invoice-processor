import pandas as pd
import streamlit as st

from common import OUTCOME_ICON, api, require_login

st.set_page_config(page_title="Review desk", page_icon="📞", layout="wide")
require_login()
st.title("📞 Review desk")
st.caption("Approval needs a verified callback **to the number recorded at onboarding**. Bank changes and released blocks need two different approvers. "
           "These rules are enforced by the backend; this page only calls it.")

state = st.radio("Queue", ["OPEN", "CALLBACK_VERIFIED", "APPROVED", "REJECTED", "FRAUD_CONFIRMED"], horizontal=True)
q = api("GET", "/reviews", params={"state": state}) or []
if not q:
    st.info(f"No cases in {state}.")
    st.stop()
st.dataframe(pd.DataFrame(q)[["invoice_id", "outcome", "vendor_id", "number", "amount", "currency", "channel", "required_approvals",
                              "bank_changed", "opened_at"]], use_container_width=True, hide_index=True)
sel = st.selectbox("Case", [r["invoice_id"] for r in q], index=0,
                   format_func=lambda i: next(f"{OUTCOME_ICON[r['outcome']]} {i} · {r['number']} · {r['amount']:,.2f} {r['currency']}" for r in q if r["invoice_id"] == i))
case = api("GET", f"/reviews/{sel}")
detail = api("GET", f"/invoices/{sel}")
if not case or not detail:
    st.stop()
rev = case["review"]
brief = detail["brief"]

c1, c2, c3 = st.columns(3)
c1.metric("State", rev["state"])
c2.metric("Approvals", f"{len(case['approvals'])} / {rev['required_approvals']}")
c3.metric("Bank change", "YES" if rev["bank_changed"] else "no")

st.markdown("#### 1 · Callback")
if brief and brief.get("callback_number"):
    st.info(f"Call the **onboarding** number: `{brief['callback_number']}`. Do not use any number, email or link from the invoice.")
else:
    st.warning("No investigator brief available (blocked invoices have none). Look up the onboarding number on the Vendor profile page.")
st.dataframe(pd.DataFrame(case["callbacks"]), use_container_width=True, hide_index=True)
if rev["state"] in ("OPEN", "CALLBACK_VERIFIED"):
    with st.form("cb"):
        dialed = st.text_input("Number you dialed")
        outcome = st.selectbox("Outcome", ["verified", "failed", "no_answer"])
        notes = st.text_area("Notes", max_chars=500)
        if st.form_submit_button("Record callback"):
            if api("POST", f"/reviews/{sel}/callback", json={"dialed": dialed, "outcome": outcome, "notes": notes}):
                st.rerun()

    st.markdown("#### 2 · Decision")
    st.dataframe(pd.DataFrame(case["approvals"]), use_container_width=True, hide_index=True)
    a, b, c = st.columns(3)
    with a:
        note = st.text_input("Approval note")
        if st.button("✅ Approve", disabled=rev["state"] != "CALLBACK_VERIFIED", help="Needs a verified callback first"):
            if api("POST", f"/reviews/{sel}/approve", json={"note": note}):
                st.rerun()
    with b:
        reason = st.text_input("Reason")
        if st.button("⛔ Reject"):
            if reason and api("POST", f"/reviews/{sel}/reject", json={"reason": reason}):
                st.rerun()
    with c:
        if st.button("🚨 Confirm fraud → threat memory"):
            if reason and api("POST", f"/reviews/{sel}/fraud", json={"reason": reason}):
                st.rerun()
            elif not reason:
                st.warning("Enter a reason")
elif rev["state"] == "APPROVED" and rev["bank_changed"] and st.session_state["role"] == "admin":
    st.markdown("#### 3 · Adopt new account (admin)")
    if st.button("Make this the vendor's verified account"):
        r = api("POST", f"/reviews/{sel}/adopt-bank")
        if r:
            st.success(f"Vault updated: …{r['adopted_last4']}")
