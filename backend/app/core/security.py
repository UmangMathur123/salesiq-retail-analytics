"""Security utilities: Argon2id password hashing, sessions, rate limiting, CSRF (NFR-07, NFR-08)."""

import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque

from app.core.config import get_settings
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

_ph = PasswordHasher()


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _ph.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    try:
        return _ph.verify(password_hash, plain_password)
    except VerifyMismatchError:
        return False


def generate_session_token() -> str:
    """Generate a cryptographically secure URL-safe session token."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Hash a session token with SHA-256 before storing or looking up."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_csrf_token(session_id: str) -> str:
    """Create an HMAC-SHA256 CSRF token bound to a session ID."""
    secret = get_settings().secret_key.encode("utf-8")
    sig = hmac.new(secret, session_id.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{session_id}:{sig}"


def verify_csrf_token(token: str, expected_session_id: str) -> bool:
    """Validate an HMAC-signed CSRF token against the active session ID."""
    if not token or ":" not in token:
        return False
    sess_part, sig_part = token.split(":", 1)
    if not hmac.compare_digest(sess_part, expected_session_id):
        return False
    expected = generate_csrf_token(expected_session_id).split(":", 1)[1]
    return hmac.compare_digest(sig_part, expected)


class InMemoryRateLimiter:
    """Sliding-window login rate limiter with optional Redis backing."""

    def __init__(self, max_attempts: int = 10, window_seconds: int = 300) -> None:
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._attempts: dict[str, deque[float]] = defaultdict(deque)

    def check_and_record(self, key: str) -> bool:
        """Record an attempt and return True if allowed, False if rate-limited."""
        now = time.monotonic()
        cutoff = now - self.window_seconds
        bucket = self._attempts[key]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= self.max_attempts:
            return False
        bucket.append(now)
        return True

    def reset(self, key: str) -> None:
        """Clear attempts for a key after successful login."""
        self._attempts.pop(key, None)


login_rate_limiter = InMemoryRateLimiter(
    max_attempts=get_settings().login_rate_limit_max,
    window_seconds=get_settings().login_rate_limit_window_seconds,
)
