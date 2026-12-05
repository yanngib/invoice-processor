"""Keyed account hashing.

A per-record salt would make equal accounts hash differently and break the
"no other vendor uses this account" lookup. We use HMAC-SHA256 with a deployment-wide
pepper (a secret kept outside the DB): deterministic for lookups, useless if the DB leaks.
"""
from __future__ import annotations

import hashlib
import hmac


def account_hmac(pepper: str, normalized_account: str) -> str:
    return hmac.new(pepper.encode(), b"acct:" + normalized_account.encode(), hashlib.sha256).hexdigest()


def phone_hmac(pepper: str, e164: str) -> str:
    return hmac.new(pepper.encode(), b"phone:" + e164.encode(), hashlib.sha256).hexdigest()


def domain_key(domain: str) -> str:
    return domain.lower().strip(".")


def last4(normalized_account: str) -> str:
    return normalized_account[-4:]


def sha256_hex(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()
