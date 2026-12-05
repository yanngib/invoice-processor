"""Bank agent: compares the account to the HMAC vault entry and holder name; checks that no
other vendor uses the same account; checks threat memory."""
from __future__ import annotations

from ..quarantine.identifiers import name_similarity
from .common import CheckContext, CheckResult, flag, unknown

A = "bank"


def check_bank(ctx: CheckContext) -> CheckResult:
    r = CheckResult(A)
    inv, v = ctx.inv, ctx.vendor

    if not inv.account_hmac:
        r.findings.append(unknown(A, "BANK_MISSING", "Invoice carries no bank details"))
        return r

    r.checks_run.append("threat_memory")
    if ctx.repo.threat("account", inv.account_hmac):
        r.findings.append(flag(A, "BANK_THREAT_HIT", "Account is on the confirmed-fraud list", last4=inv.account_last4 or ""))

    r.checks_run.append("format")
    if inv.account_kind == "iban" and inv.iban_valid is False:
        r.findings.append(flag(A, "BANK_IBAN_INVALID", "IBAN fails checksum/length validation", last4=inv.account_last4 or ""))
    if inv.account_country and inv.bic_country and inv.account_country != inv.bic_country:
        r.findings.append(flag(A, "BANK_COUNTRY_MISMATCH", "IBAN country differs from BIC country",
                               iban_country=inv.account_country, bic_country=inv.bic_country))

    r.checks_run.append("shared_account")
    owners = [o for o in ctx.repo.vault_owners(inv.account_hmac) if o != ctx.vendor_id]
    if owners:
        r.findings.append(flag(A, "BANK_SHARED_WITH_OTHER_VENDOR", "Account belongs to a different vendor",
                               other_vendor_count=len(owners), last4=inv.account_last4 or ""))

    if v is None or ctx.vendor_id is None:
        r.findings.append(unknown(A, "BANK_VENDOR_UNRESOLVED", "No vendor to compare the account against"))
        return r

    r.checks_run.append("vault_match")
    vault = ctx.repo.vault_entries(ctx.vendor_id)
    if not vault:
        r.findings.append(unknown(A, "BANK_NO_VAULT", "Vendor has no verified account in the vault"))
        return r

    match = next((e for e in vault if e["account_hmac"] == inv.account_hmac), None)
    if match is None:
        r.findings.append(flag(A, "BANK_CHANGED", "Account differs from the vendor's verified account",
                               invoice_last4=inv.account_last4 or "", vault_last4=[e["last4"] for e in vault]))
    else:
        r.checks_run.append("holder_name")
        if inv.account_holder:
            sim = name_similarity(inv.account_holder, match["holder_name"])
            if sim < 0.6:
                r.findings.append(flag(A, "BANK_HOLDER_MISMATCH", "Account-holder name does not match the vault",
                                       similarity=round(sim, 2), holder=inv.account_holder))
            elif sim < 0.88:
                r.findings.append(flag(A, "BANK_HOLDER_PARTIAL", "Account-holder name only partly matches the vault",
                                       similarity=round(sim, 2), holder=inv.account_holder))
        else:
            r.findings.append(unknown(A, "BANK_HOLDER_MISSING", "No account-holder name to compare"))
        if v.country and inv.account_country and inv.account_kind == "iban" and inv.account_country != v.country:
            # same account as vault but country differs from profile: profile/vault inconsistency
            r.findings.append(flag(A, "BANK_COUNTRY_MISMATCH", "Account country differs from the vendor's country",
                                   iban_country=inv.account_country, vendor_country=v.country))
    return r
