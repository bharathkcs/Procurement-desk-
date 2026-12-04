"""Bid-link tokens (AC-03.1): 32 random bytes, URL-safe; only SHA-256 is stored."""
from __future__ import annotations

import hashlib
import secrets


def new_token() -> tuple[str, str]:
    tok = secrets.token_urlsafe(32)
    return tok, hash_token(tok)


def hash_token(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


def receipt_number(package_code: str, vendor_idx: int, version: int) -> str:
    return f"RCPT-{package_code}-{vendor_idx:03d}-v{version}-{secrets.token_hex(3).upper()}"
