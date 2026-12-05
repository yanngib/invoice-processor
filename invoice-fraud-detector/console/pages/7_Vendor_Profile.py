import pandas as pd
import streamlit as st

from common import api, require_login

st.set_page_config(page_title="Vendor profile", page_icon="🏢", layout="wide")
require_login()
st.title("🏢 Vendor profile (read-only)")
st.caption("Semantic memory. Written only by onboarding and the review desk after human verification — never by agents.")

vs = api("GET", "/vendors") or []
if not vs:
    st.stop()
vid = st.selectbox("Vendor", [v["vendor_id"] for v in vs], format_func=lambda i: next(f"{i} · {v['legal_name']}" for v in vs if v["vendor_id"] == i))
d = api("GET", f"/vendors/{vid}")
if not d:
    st.stop()
p = d["profile"]
c1, c2 = st.columns(2)
with c1:
    st.subheader(p["legal_name"])
    st.write(f"**Country:** {p['country']}  \n**Currency:** {p['currency']}  \n**Status:** {p['status']}  \n**Channels:** {', '.join(p['channels'])}  \n"
             f"**Domains:** {', '.join(p['domains'])}  \n**Onboarding callback number:** `{p['contact_phone']}`  \n**Known sender numbers:** {', '.join(p['phones']) or '—'}")
with c2:
    st.write(f"**Invoicing:** {p['cadence']}, received on days {p['window_start_day']}–{p['window_end_day']} of the month  \n"
             f"**Invoice prefix:** {p['invoice_prefix']}  \n**PO required:** {p['requires_po']}")
    b = d["baseline"]
    if b:
        st.write(f"**Amount baseline (trusted invoices only):** median {b['median']:,.2f}, MAD {b['mad']:,.2f}, n={b['n']}")

st.subheader("Bank vault (hashed; last 4 shown)")
st.dataframe(pd.DataFrame(d["vault"]), use_container_width=True, hide_index=True)
st.subheader("Open purchase orders")
st.dataframe(pd.DataFrame(d["open_pos"]) if d["open_pos"] else pd.DataFrame(columns=["po_number"]), use_container_width=True, hide_index=True)
st.subheader("Recent invoices (trust level and outcome)")
st.dataframe(pd.DataFrame(d["history"]), use_container_width=True, hide_index=True)
