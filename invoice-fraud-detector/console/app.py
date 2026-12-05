import pandas as pd
import streamlit as st

from common import OUTCOME_ICON, api, require_login

st.set_page_config(page_title="InvoiceGuard · Inbox", page_icon="🛡️", layout="wide")
require_login()
st.title("🛡️ Inbox")
st.caption("Every inbound invoice with the policy decision. Held and blocked invoices never reach the payment outbox without a verified callback and approval.")

status = st.radio("Show", ["All", "AUTO_APPROVE", "HOLD", "BLOCK"], horizontal=True)
rows = api("GET", "/invoices", params={"status": status} if status != "All" else None) or []

c = st.columns(4)
allrows = rows if status == "All" else (api("GET", "/invoices") or [])
for col, o in zip(c, ["AUTO_APPROVE", "HOLD", "BLOCK"]):
    col.metric(f"{OUTCOME_ICON[o]} {o}", sum(1 for r in allrows if r["outcome"] == o))
c[3].metric("💸 In payment outbox", sum(1 for r in allrows if r["payment"]))

if rows:
    df = pd.DataFrame(rows)
    df.insert(0, "", df["outcome"].map(lambda o: OUTCOME_ICON.get(o)))
    df["vendor"] = df["vendor_id"].fillna("⚠ " + df["claimed_vendor_id"].fillna("unknown"))
    st.dataframe(df[["", "invoice_id", "vendor", "channel", "number", "amount", "currency", "outcome", "rule", "soft_score",
                     "review_state", "payment", "trust", "received_at"]], use_container_width=True, hide_index=True)
    pick = st.selectbox("Open invoice", [r["invoice_id"] for r in rows])
    if st.button("Go to invoice detail"):
        st.session_state["selected_invoice"] = pick
        st.switch_page("pages/2_Invoice_Detail.py")
else:
    st.info("Nothing here yet.")
