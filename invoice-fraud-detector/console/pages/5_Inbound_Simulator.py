import json

import streamlit as st

from common import OUTCOME_ICON, api, require_login

st.set_page_config(page_title="Inbound simulator", page_icon="📨", layout="wide")
require_login()
st.title("📨 Inbound simulator")
st.caption("Load a labelled fraud scenario (or paste your own extractor JSON), edit it, and submit it through the real pipeline. "
           "Needs role reviewer or higher. Same invoice number twice = duplicate; change `submission_id` for a fresh run.")

scen = api("GET", "/simulator/scenarios") or []
tab1, tab2 = st.tabs(["Scenario library", "Paste / upload JSON"])
payload = None
with tab1:
    if scen:
        names = [s["name"] for s in scen]
        pick = st.selectbox("Scenario", names)
        s = scen[names.index(pick)]
        st.write(f"**{s['description']}**  \nExpected: `{s['expected']['outcome']}`" +
                 (f" · must flag `{', '.join(s['expected']['must_include'])}`" if s["expected"]["must_include"] else ""))
        text = st.text_area("Invoice JSON", json.dumps(s["invoice"], indent=2, ensure_ascii=False), height=380, key=f"t_{pick}")
        if st.button("Submit scenario", type="primary"):
            payload = text
    else:
        st.info("No scenarios found on the server (IG_SCENARIO_DIR).")
with tab2:
    up = st.file_uploader("Extractor JSON file", type="json")
    pasted = st.text_area("…or paste JSON", height=200, key="pasted")
    if st.button("Submit pasted/uploaded JSON"):
        payload = up.read().decode() if up else pasted

if payload:
    try:
        body = json.loads(payload)
    except json.JSONDecodeError as e:
        st.error(f"Invalid JSON: {e}")
        st.stop()
    res = api("POST", "/ingest/invoices", json=body, ok_codes=(200,))
    if res:
        st.subheader(f"{OUTCOME_ICON.get(res['status'])} {res['status']}" + ("  (replay of an earlier submission)" if res.get("replayed") else ""))
        st.write(f"Rule: `{res.get('rule')}` · soft score {res.get('soft_score')} · payment: **{res.get('payment') or 'not released'}**")
        for r in res.get("reasons", []):
            st.write("•", r)
        st.write("Findings:", ", ".join(f"`{c}`" for c in res.get("finding_codes", [])) or "none")
        st.session_state["selected_invoice"] = res["invoice_id"]
        st.page_link("pages/2_Invoice_Detail.py", label="Open invoice detail →")
