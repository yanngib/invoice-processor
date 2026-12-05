"""Authentication & authorisation primitives (stdlib only).

* Passwords: scrypt.
* Session tokens: HMAC-signed `payload.signature`, with expiry.
* Machine ingest: HMAC-SHA256 over `timestamp.body`, with a replay window.
* Roles are ordered: viewer < reviewer < approver < admin.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from collections import defaultdict, deque

ROLES = ["viewer", "reviewer", "approver", "admin"]


def role_at_least(role: str, needed: str) -> bool:
    return role in ROLES and ROLES.index(role) >= ROLES.index(needed)


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, dk = stored.split("$")
        cand = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1)
        return hmac.compare_digest(cand.hex(), dk)
    except Exception:
        return False


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def issue_token(key: str, username: str, role: str, ttl_s: int) -> str:
    payload = _b64(json.dumps({"u": username, "r": role, "exp": int(time.time()) + ttl_s}).encode())
    sig = _b64(hmac.new(key.encode(), payload.encode(), hashlib.sha256).digest())
    return f"{payload}.{sig}"


def verify_token(key: str, token: str) -> dict | None:
    try:
        payload, sig = token.split(".")
        good = _b64(hmac.new(key.encode(), payload.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, good):
            return None
        data = json.loads(_unb64(payload))
        if data["exp"] < time.time():
            return None
        return {"username": data["u"], "role": data["r"]}
    except Exception:
        return None


def sign_ingest(secret: str, timestamp: str, body: bytes) -> str:
    return hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def verify_ingest(secret: str, timestamp: str, body: bytes, signature: str, window_s: int = 300) -> bool:
    try:
        if abs(time.time() - float(timestamp)) > window_s:
            return False
    except ValueError:
        return False
    return hmac.compare_digest(sign_ingest(secret, timestamp, body), signature or "")


class RateLimiter:
    """Sliding-window limiter, per key."""

    def __init__(self, per_minute: int):
        self.per_minute, self._hits = per_minute, defaultdict(deque)

    def allow(self, key: str) -> bool:
        now, q = time.monotonic(), self._hits[key]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self.per_minute:
            return False
        q.append(now)
        return True
