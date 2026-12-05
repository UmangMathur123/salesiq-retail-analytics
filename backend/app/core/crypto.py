"""Envelope-style authenticated encryption for connector credentials (never logged or returned)."""

import base64
import hashlib
import json
from typing import Any

from app.core.config import get_settings
from cryptography.fernet import Fernet, InvalidToken


def _derive_fernet_key() -> bytes:
    """Derive a deterministic 32-byte URL-safe Fernet key from DATA_ENCRYPTION_KEY or SECRET_KEY."""
    settings = get_settings()
    raw = (settings.data_encryption_key or settings.secret_key).encode("utf-8")
    digest = hashlib.sha256(raw).digest()
    return base64.urlsafe_b64encode(digest)


def encrypt_credentials(data: dict[str, Any]) -> str:
    """Encrypt a credentials dict using authenticated AES-128-CBC + HMAC-SHA256 (Fernet)."""
    if not data:
        return ""
    f = Fernet(_derive_fernet_key())
    payload = json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return f.encrypt(payload).decode("utf-8")


def decrypt_credentials(token: str | None) -> dict[str, Any]:
    """Decrypt stored credentials dict; returns empty dict if blank."""
    if not token:
        return {}
    f = Fernet(_derive_fernet_key())
    try:
        raw = f.decrypt(token.encode("utf-8"))
        return json.loads(raw.decode("utf-8"))
    except (InvalidToken, json.JSONDecodeError) as exc:
        raise ValueError("Unable to decrypt stored connection credentials.") from exc
