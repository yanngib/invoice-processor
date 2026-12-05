import streamlit as st

from common import api, invoice_picker, require_login

st.set_page_config(page_title="Investigator", page_icon="🕵️", layout="wide")
require_login()
st.title("🕵️ Investigator panel")
st.caption("Runs only on HOLD. Read-only tools, step/token/time budget, sees structured findings only, cannot approve or block. "
           "The callback number is always taken from the onboarding profile, never from model output.")

iid = invoice_picker("Held invoice", status="HOLD")
if not iid:
    st.stop()
d = api("GET", f"/invoices/{iid}")
brief = d and d["brief"]
if not brief:
    st.warning("No brief for this invoice.")
    st.stop()

src = {"llm": "🤖 Claude (LLM)", "template": "📋 Template (no API key)", "template_fallback": "📋 Template (fallback)"}[brief["source"]]
c = st.columns(4)
c[0].metric("Source", src)
c[1].metric("Steps used", brief["steps_used"])
c[2].metric("Tokens used", brief["tokens_used"])
c[3].metric("Callback number (onboarding)", brief["callback_number"] or "missing")
for n in brief["notes"]:
    st.caption(f"ℹ️ {n}")

st.subheader("Summary")
st.write(brief["summary"])
l, r = st.columns(2)
with l:
    st.subheader("Why it is suspicious (ranked)")
    for i, s in enumerate(brief["suspicion_ranking"], 1):
        st.write(f"{i}. {s}")
    st.subheader("Questions to ask")
    for s in brief["questions"]:
        st.write("•", s)
with r:
    st.subheader("What to verify")
    for s in brief["verify_steps"]:
        st.write("☐", s)
    st.subheader("Callback script")
    st.info(brief["callback_script"])
st.page_link("pages/3_Review_Desk.py", label="Go to the review desk →")
