"""Identity agent: is this really the vendor? (channel, sender domain incl. lookalikes,
Reply-To, email authentication, sender number for non-email channels, threat memory,
supplier name / tax id printed on the invoice)."""
from __future__ import annotations

import re

from ..quarantine import identifiers as ids
from ..security.hashing import domain_key, phone_hmac
from ..security.masking import mask_phone
from .common import CheckContext, CheckResult, flag, unknown

A = "identity"


def normalize_tax_id(s: str | None) -> str:
    """Compare tax ids ignoring spaces, dashes, dots and case ("110-294-174" == "110 294 174")."""
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def check_identity(ctx: CheckContext) -> CheckResult:
    r = CheckResult(A)
    inv, v = ctx.inv, ctx.vendor
    max_dist = ctx.policy.cfg("identity").get("lookalike_max_edit_distance", 2)

    # threat memory first (independent of vendor profile)
    r.checks_run.append("threat_memory")
    if inv.sender_domain and ctx.repo.threat("domain", domain_key(inv.sender_domain)):
        r.findings.append(flag(A, "ID_THREAT_HIT", "Sender domain is on the confirmed-fraud list", domain=inv.sender_domain))
    if inv.sender_phone and ctx.repo.threat("phone", phone_hmac(ctx.pepper, inv.sender_phone)):
        r.findings.append(flag(A, "ID_THREAT_HIT", "Sender number is on the confirmed-fraud list", kind="phone"))

    if v is None:
        r.findings.append(unknown(A, "ID_VENDOR_UNRESOLVED", "Vendor not found in semantic memory; cannot verify identity",
                                  claimed=inv.claimed_vendor_id or inv.vendor_name or "none"))
        return r

    # supplier printed on the invoice (only when the extractor supplied it)
    sup = inv.supplier
    if sup is not None and (sup.name or sup.tax_id):
        r.checks_run.append("supplier")
        if sup.name:
            sim = ids.name_similarity(sup.name, v.legal_name)
            if sim < 0.6:
                r.findings.append(flag(A, "ID_SUPPLIER_NAME_MISMATCH", "Supplier on the invoice is not the vendor",
                                       similarity=round(sim, 2), supplier=sup.name))
            elif sim < 0.88:
                r.findings.append(flag(A, "ID_SUPPLIER_NAME_PARTIAL", "Supplier name only partly matches the vendor",
                                       similarity=round(sim, 2), supplier=sup.name))
        if sup.tax_id and v.tax_id and normalize_tax_id(sup.tax_id) != normalize_tax_id(v.tax_id):
            r.findings.append(flag(A, "ID_SUPPLIER_TAX_ID_MISMATCH", "Supplier tax id differs from the one recorded at onboarding",
                                   invoice_tax_id=sup.tax_id))

    # channel
    r.checks_run.append("channel")
    if inv.channel not in v.channels:
        r.findings.append(flag(A, "ID_CHANNEL_NOT_ONBOARDED", "Invoice arrived on a channel the vendor never used",
                               channel=inv.channel, onboarded=v.channels))

    if inv.channel == "email":
        r.checks_run += ["sender_domain", "reply_to", "email_auth"]
        if not inv.sender_domain:
            r.findings.append(unknown(A, "ID_SENDER_MISSING", "Email channel without a parsable sender address"))
        else:
            rel, matched = ids.domain_relation(inv.sender_domain, v.domains, max_dist)
            if rel == "lookalike":
                r.findings.append(flag(A, "ID_DOMAIN_LOOKALIKE", "Sender domain imitates an onboarded domain",
                                       sender_domain=inv.sender_domain, looks_like=matched))
            elif rel == "different":
                r.findings.append(flag(A, "ID_DOMAIN_NOT_ONBOARDED", "Sender domain is not an onboarded domain",
                                       sender_domain=inv.sender_domain, onboarded=v.domains))
            # exact or subdomain of onboarded -> ok

            if inv.sender_display_name and rel in ("lookalike", "different"):
                if ids.name_similarity(inv.sender_display_name, v.legal_name) >= 0.8:
                    r.findings.append(flag(A, "ID_DISPLAY_NAME_SPOOF", "Display name matches vendor but domain does not",
                                           display_name=inv.sender_display_name))

        if inv.reply_to_domain and inv.reply_to_domain != inv.sender_domain:
            rel, _ = ids.domain_relation(inv.reply_to_domain, v.domains, max_dist)
            if rel not in ("exact", "subdomain"):
                r.findings.append(flag(A, "ID_REPLYTO_MISMATCH", "Reply-To points to a different, non-onboarded domain",
                                       sender_domain=inv.sender_domain or "", reply_to_domain=inv.reply_to_domain))

        auth = inv.email_auth
        if auth is None or (auth.spf is None and auth.dkim is None and auth.dmarc is None):
            r.findings.append(unknown(A, "ID_AUTH_MISSING", "No SPF/DKIM/DMARC results supplied"))
        else:
            failed = [n for n, val in (("spf", auth.spf), ("dkim", auth.dkim), ("dmarc", auth.dmarc))
                      if val in ("fail", "softfail", "permerror")]
            if auth.dmarc == "fail" or len(failed) >= 2:
                r.findings.append(flag(A, "ID_AUTH_FAIL", "Email authentication failed",
                                       spf=auth.spf or "none", dkim=auth.dkim or "none", dmarc=auth.dmarc or "none"))
            elif not any(val == "pass" for val in (auth.spf, auth.dkim, auth.dmarc)):
                r.findings.append(unknown(A, "ID_AUTH_NO_PASS", "No email authentication mechanism passed"))
    else:
        r.checks_run.append("sender_phone")
        if not inv.sender_phone:
            r.findings.append(unknown(A, "ID_PHONE_MISSING", "Non-email channel without a sender number"))
        else:
            known = {ids.normalize_phone(p) for p in ([v.contact_phone] + v.phones)}
            if inv.sender_phone not in known:
                r.findings.append(flag(A, "ID_PHONE_MISMATCH", "Sender number is not a number recorded at onboarding",
                                       sender_phone=mask_phone(inv.sender_phone)))
    return r
