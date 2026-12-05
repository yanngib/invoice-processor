import json

import pandas as pd
import streamlit as st

from common import api, require_login

st.set_page_config(page_title="Security & audit", page_icon="🔐", layout="wide")
require_login()
st.title("🔐 Security & audit")

v = api("GET", "/security/audit/verify")
if v:
    if v["ok"]:
        st.success(f"Audit chain intact — {v['entries']} entries, head `{v['head'][:16]}…`")
    else:
        st.error(f"🚨 AUDIT CHAIN BROKEN at entry {v['broken_at']}: {v['reason']}")

m = api("GET", "/security/metrics")
if m:
    st.subheader("Decisions & health")
    c = st.columns(5)
    for col, o in zip(c, ["AUTO_APPROVE", "HOLD", "BLOCK"]):
        col.metric(o, m["decisions"].get(o, 0))
    c[3].metric("Oldest open hold (h)", m["oldest_open_hold_hours"])
    c[4].metric("Payment outbox", m["outbox"])
    l, r = st.columns(2)
    with l:
        st.caption("Flag frequency")
        if m["flag_frequency"]:
            st.bar_chart(pd.Series(m["flag_frequency"]).sort_values())
    with r:
        st.caption("Investigator brief source")
        st.bar_chart(pd.Series(m["briefs"]))
    st.caption(f"Policy {m['policy']['version']} · sha256 `{m['policy']['hash'][:16]}…`")
    with st.expander("Span statistics (OpenTelemetry)"):
        st.dataframe(pd.DataFrame(m["spans"]), use_container_width=True, hide_index=True)

st.subheader("Threat memory (confirmed-bad indicators)")
t = api("GET", "/security/threats") or []
st.dataframe(pd.DataFrame(t) if t else pd.DataFrame(columns=["kind", "display", "reason"]), use_container_width=True, hide_index=True)

st.subheader("Audit log (latest 100, masked)")
a = api("GET", "/security/audit", params={"limit": 100}) or []
if a:
    df = pd.DataFrame(a)
    df["hash"] = df["hash"].str[:12]
    st.dataframe(df, use_container_width=True, hide_index=True)
