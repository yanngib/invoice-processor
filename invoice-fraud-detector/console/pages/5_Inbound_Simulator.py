import hashlib
import json
from datetime import date, datetime, time, timezone

import streamlit as st

from common import OUTCOME_ICON, api, require_login
from workbench import build_submission, previous_month, workbench_invoices

st.set_page_config(page_title="Inbound simulator", page_icon="📨", layout="wide")
require_login()
st.title("📨 Inbound simulator")
st.caption("Load a labelled fraud scenario, paste your own extractor JSON, or import a result from the extraction "
           "workbench; edit it, and submit it through the real pipeline. Needs role reviewer or higher. "
           "Each loaded scenario gets a fresh `submission_id`; the same invoice number twice is still flagged as a duplicate.")


def fresh_id(base: str) -> str:
    return f"{base}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')[:-3]}"


def scenario_doc(s: dict) -> dict:
    """The scenario's invoice with a submission id unique to this load. Kept in the session so that pressing
    Submit twice is a replay (same id, same content), not a second invoice."""
    key = f"scen_sid_{s['name']}"
    if key not in st.session_state:
        st.session_state[key] = fresh_id(s["invoice"].get("submission_id") or "scen")
    return {**s["invoice"], "submission_id": st.session_state[key]}



scen = api("GET", "/simulator/scenarios") or []
tab1, tab2, tab3 = st.tabs(["Scenario library", "Paste / upload JSON", "From extraction workbench"])
payload = None
with tab1:
    if scen:
        names = [s["name"] for s in scen]
        pick = st.selectbox("Scenario", names)
        s = scen[names.index(pick)]
        st.write(f"**{s['description']}**  \nExpected: `{s['expected']['outcome']}`" +
                 (f" · must flag `{', '.join(s['expected']['must_include'])}`" if s["expected"]["must_include"] else ""))
        doc = scenario_doc(s)
        text = st.text_area("Invoice JSON", json.dumps(doc, indent=2, ensure_ascii=False), height=380,
                            key=f"t_{pick}_{doc['submission_id']}")
        b1, b2 = st.columns([1, 4])
        if b1.button("Submit scenario", type="primary"):
            payload = text
        if b2.button("New submission id", help="Load the scenario again under a new id, discarding edits"):
            st.session_state.pop(f"scen_sid_{s['name']}", None)
            st.rerun()
    else:
        st.info("No scenarios found on the server (IG_SCENARIO_DIR).")
with tab2:
    up = st.file_uploader("Extractor JSON file", type="json")
    pasted = st.text_area("…or paste JSON", height=200, key="pasted")
    if st.button("Submit pasted/uploaded JSON"):
        payload = up.read().decode() if up else pasted
with tab3:
    st.write("Upload a result from the **Invoice Processing Workbench** (one file's JSON, or its *Export all* file). "
             "The workbench reads the document; add how the invoice **arrived** below, as the mail or WhatsApp gateway would.")
    wb = st.file_uploader("Workbench JSON", type="json", key="wb_file")
    found = []
    if wb:
        try:
            found = workbench_invoices(json.loads(wb.getvalue().decode("utf-8")))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            st.error(f"Invalid JSON: {e}")
        if wb and not found:
            st.warning("No invoices in this file (a failed or unfinished result has none).")
    if found:
        pick = st.selectbox("Invoice", range(len(found)), format_func=lambda i: found[i]["label"])
        item = found[pick]
        inv = item["invoice"]
        if item["status"] and item["status"] != "valid":
            issues = (inv.get("validation") or {}).get("issues") or []
            st.warning(f"The workbench marked this invoice **{item['status'].replace('_', ' ')}**: "
                       + ("; ".join(i.get("message", i.get("code", "")) for i in issues[:5]) or "see its JSON"))
        vendors = api("GET", "/vendors") or []
        options = [v["vendor_id"] for v in vendors] + ["(not onboarded)"]
        by_id = {v["vendor_id"]: v for v in vendors}
        supplier = (inv.get("supplier") or {}).get("name") or ""
        guess = next((v["vendor_id"] for v in vendors if supplier and v["legal_name"].lower() == supplier.lower()), options[0])
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**Who sent it**")
            vid = st.selectbox("Claimed vendor", options, index=options.index(guess),
                               format_func=lambda x: f"{x} · {by_id[x]['legal_name']}" if x in by_id else x)
            vprof = by_id.get(vid)
            vname = st.text_input("Vendor name", vprof["legal_name"] if vprof else supplier)
            channel = st.selectbox("Channel", ["email", "whatsapp", "sms", "portal"])
            if channel == "email":
                dom = (vprof or {}).get("domains", ["example.com"])[0]
                sender = st.text_input("Sender address", f"billing@{dom}")
                reply_to = st.text_input("Reply-To (optional)", "")
                a1, a2, a3 = st.columns(3)
                res_opts = ["pass", "fail", "softfail", "neutral", "none"]
                auth = {"spf": a1.selectbox("SPF", res_opts), "dkim": a2.selectbox("DKIM", res_opts),
                        "dmarc": a3.selectbox("DMARC", res_opts)}
                phone = None
            else:
                phone = st.text_input("Sender number (E.164)", (vprof or {}).get("contact_phone", "") if vprof else "")
                sender = reply_to = auth = None
            rdate = st.date_input("Received on", date.today())
            rtime = st.time_input("at (UTC)", time(9, 0))
        with c2:
            st.markdown("**Payment and billing**")
            iban = st.text_input("IBAN (or leave empty and give an account number)")
            acct = st.text_input("Account number", "")
            holder = st.text_input("Account holder", vname)
            st.caption("The workbench does not extract the billing period; monthly vendors are held without one.")
            use_period = st.checkbox("Add billing period", True)
            ps, pe = previous_month(rdate)
            period = (st.date_input("Period start", ps), st.date_input("Period end", pe)) if use_period else None
            po = st.text_input("PO number (optional)", "")
            default_conf = 0.95 if item["status"] == "valid" else 0.7
            conf = st.number_input("Extraction confidence", 0.0, 1.0, default_conf, 0.05,
                                   help="Your estimate of the extraction quality. Below 0.80 adds a soft flag. "
                                        "Defaults to 0.95 for invoices the workbench validated, 0.70 otherwise.")
        # one submission id per uploaded file + invoice; a fresh upload gets a fresh id
        sid_key = f"wb_sid_{wb.file_id}_{pick}"
        if sid_key not in st.session_state:
            st.session_state[sid_key] = f"wb-{inv.get('invoice_number') or 'x'}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
        sub_id = st.session_state[sid_key]
        doc = build_submission(inv, submission_id=sub_id, vendor_id=None if vid not in by_id else vid, vendor_name=vname,
                               channel=channel, received_at=datetime.combine(rdate, rtime, tzinfo=timezone.utc),
                               sender_address=sender, sender_phone=phone, reply_to=reply_to, email_auth=auth,
                               iban=iban, account_number=acct, account_holder=holder, period=period, po_number=po,
                               extraction_confidence=conf)
        generated = json.dumps(doc, indent=2, ensure_ascii=False)
        # keyed on the generated JSON: changing the form refreshes the box; hand edits stay until then
        text3 = st.text_area("Submission JSON (editable)", generated, height=380,
                             key="wb_json_" + hashlib.sha256(generated.encode()).hexdigest()[:16])
        if st.button("Submit workbench invoice", type="primary"):
            payload = text3

res = None
if payload:
    try:
        body = json.loads(payload)
    except json.JSONDecodeError as e:
        st.error(f"Invalid JSON: {e}")
        st.stop()
    st.session_state.pop("retry_body", None)
    res = api("POST", "/ingest/invoices", json=body, ok_codes=(200, 409))
    if res is not None and "status" not in res:   # 409: id already used for different content
        sid = body.get("idempotency_key") or body.get("submission_id")
        st.session_state["retry_body"] = {**body, "submission_id": fresh_id(str(body.get("submission_id") or "sim")),
                                          "idempotency_key": None}
        st.session_state["retry_msg"] = (f"409: submission id `{sid}` was already used for different content. The API "
                                         "refuses this so that a replayed or tampered message cannot replace an earlier invoice.")
        res = None
if st.session_state.get("retry_body"):
    box = st.empty()
    with box.container():
        st.error(st.session_state["retry_msg"])
        retry = st.button(f"Submit again as {st.session_state['retry_body']['submission_id']}", type="primary")
    if retry:
        box.empty()
        res = api("POST", "/ingest/invoices", json=st.session_state.pop("retry_body"), ok_codes=(200,))
if res:
    st.subheader(f"{OUTCOME_ICON.get(res['status'])} {res['status']}" + ("  (replay of an earlier submission)" if res.get("replayed") else ""))
    st.write(f"Rule: `{res.get('rule')}` · soft score {res.get('soft_score')} · payment: **{res.get('payment') or 'not released'}**")
    for r in res.get("reasons", []):
        st.write("•", r)
    st.write("Findings:", ", ".join(f"`{c}`" for c in res.get("finding_codes", [])) or "none")
    st.session_state["selected_invoice"] = res["invoice_id"]
    st.page_link("pages/2_Invoice_Detail.py", label="Open invoice detail →")
