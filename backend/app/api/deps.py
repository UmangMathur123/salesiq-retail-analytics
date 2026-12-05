"""FastAPI dependencies for authentication, CSRF, and RBAC (FR-01, FR-02, NFR-08)."""

import datetime as dt
from collections.abc import Callable

from app.api.errors import APIError
from app.core.config import get_settings
from app.core.security import hash_token, verify_csrf_token
from app.db.models import Session, User, UserRole
from app.db.session import get_db
from fastapi import Cookie, Depends, Header, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

SESSION_COOKIE_NAME = "ssip_session"


def _extract_bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


async def get_current_session_and_user(
    request: Request,
    authorization: str | None = Header(default=None),
    ssip_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    x_csrf_token: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> tuple[Session, User]:
    """Authenticate request via Bearer token or session cookie with expiry/revocation checks."""
    bearer = _extract_bearer(authorization)
    raw_token = bearer or ssip_session
    used_cookie = bearer is None and ssip_session is not None

    if not raw_token:
        raise APIError(status.HTTP_401_UNAUTHORIZED, "unauthorized", "Authentication required.")

    token_digest = hash_token(raw_token)
    stmt = select(Session, User).join(User, Session.user_id == User.user_id).where(Session.token_hash == token_digest)
    row = (await db.execute(stmt)).first()
    if not row:
        raise APIError(status.HTTP_401_UNAUTHORIZED, "invalid_session", "Invalid session.")

    sess, user = row
    now = dt.datetime.now(dt.UTC)
    expires_at = sess.expires_at.replace(tzinfo=dt.UTC) if sess.expires_at.tzinfo is None else sess.expires_at
    if sess.revoked_at is not None or expires_at <= now:
        raise APIError(
            status.HTTP_401_UNAUTHORIZED,
            "session_expired",
            "Session has expired or been revoked.",
        )

    if not user.active:
        raise APIError(status.HTTP_403_FORBIDDEN, "user_disabled", "User account is disabled.")

    settings = get_settings()
    if used_cookie and settings.csrf_enabled and request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
        if not x_csrf_token or not verify_csrf_token(x_csrf_token, sess.session_id):
            raise APIError(status.HTTP_403_FORBIDDEN, "csrf_failed", "CSRF token invalid or missing.")

    return sess, user


async def get_current_user(
    pair: tuple[Session, User] = Depends(get_current_session_and_user),
) -> User:
    """Return authenticated User."""
    return pair[1]


def require_roles(*allowed_roles: UserRole) -> Callable[..., User]:
    """Dependency factory enforcing Viewer/Analyst/Admin role permissions."""

    async def _checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed_roles:
            raise APIError(
                status.HTTP_403_FORBIDDEN,
                "forbidden",
                f"Role '{user.role.value}' is not permitted for this action.",
            )
        return user

    return _checker
