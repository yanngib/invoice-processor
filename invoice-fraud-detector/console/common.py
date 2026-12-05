"""Shared helpers for the console. The console is an API client only: it never touches the DB."""
from __future__ import annotations

import os

import requests
import streamlit as st

API_URL = os.environ.get("IG_API_URL", "http://localhost:8000").rstrip("/")

OUTCOME_ICON = {"AUTO_APPROVE": "🟢", "HOLD": "🟠", "BLOCK": "🔴", None: "⚪"}
SEV_ICON = {"critical": "🟥", "hard": "🟧", "soft": "🟨", None: "⬜"}


def login_sidebar() -> None:
    with st.sidebar:
        st.markdown("### InvoiceGuard")
        if st.session_state.get("token"):
            st.success(f"{st.session_state['username']} · {st.session_state['role']}")
            if st.button("Log out"):
                for k in ("token", "role", "username"):
                    st.session_state.pop(k, None)
                st.rerun()
        else:
            with st.form("login"):
                u = st.text_input("Username")
                p = st.text_input("Password", type="password")
                if st.form_submit_button("Log in"):
                    try:
                        r = requests.post(f"{API_URL}/auth/login", json={"username": u, "password": p}, timeout=10)
                    except requests.RequestException as e:
                        st.error(f"API unreachable: {e}")
                        return
                    if r.ok:
                        d = r.json()
                        st.session_state.update(token=d["token"], role=d["role"], username=d["username"])
                        st.rerun()
                    else:
                        st.error("Invalid credentials")
        try:
            h = requests.get(f"{API_URL}/healthz", timeout=5).json()
            st.caption(f"policy v{h['policy_version']} · {h['policy_hash']} · LLM: {h['llm']}")
        except Exception:
            st.caption("API unreachable")


def require_login() -> None:
    login_sidebar()
    if not st.session_state.get("token"):
        st.info("Log in from the sidebar to continue.")
        st.stop()


def api(method: str, path: str, *, ok_codes: tuple[int, ...] = (200,), **kw):
    """Call the API with the session token. Returns parsed JSON, or None after showing the server's reason."""
    headers = {"Authorization": f"Bearer {st.session_state.get('token', '')}"}
    try:
        r = requests.request(method, f"{API_URL}{path}", headers=headers, timeout=30, **kw)
    except requests.RequestException as e:
        st.error(f"API unreachable: {e}")
        return None
    if r.status_code in ok_codes:
        return r.json()
    try:
        detail = r.json().get("detail", r.text)
    except Exception:
        detail = r.text
    st.error(f"{r.status_code}: {detail}")
    if r.status_code == 401:
        for k in ("token", "role", "username"):
            st.session_state.pop(k, None)
    return None


def invoice_picker(label: str = "Invoice", status: str | None = None, key: str = "inv") -> str | None:
    rows = api("GET", "/invoices", params={"status": status} if status else None) or []
    if not rows:
        st.info("No invoices yet. Use the Inbound simulator to submit one.")
        return None
    ids = [r["invoice_id"] for r in rows]
    default = st.session_state.get("selected_invoice")
    idx = ids.index(default) if default in ids else 0
    labels = {r["invoice_id"]: f"{OUTCOME_ICON.get(r['outcome'])} {r['invoice_id']} · {r['vendor_id'] or r['claimed_vendor_id']} · "
                               f"{r['number']} · {r['amount']:,.2f} {r['currency']}" for r in rows}
    sel = st.selectbox(label, ids, index=idx, format_func=lambda i: labels[i], key=key)
    st.session_state["selected_invoice"] = sel
    return sel
