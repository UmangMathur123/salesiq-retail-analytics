"""Authentication, user management, and audit log routes (FR-01 to FR-04)."""

import datetime as dt
import uuid

from app.api.deps import (
    SESSION_COOKIE_NAME,
    get_current_session_and_user,
    get_current_user,
    require_roles,
)
from app.api.errors import APIError
from app.api.schemas import (
    LoginRequest,
    LoginResponse,
    UserCreateRequest,
    UserOut,
    UserUpdateRequest,
)
from app.core.config import get_settings
from app.core.security import (
    generate_csrf_token,
    generate_session_token,
    hash_password,
    hash_token,
    login_rate_limiter,
    verify_password,
)
from app.db.models import AuditLog, Session, User, UserRole
from app.db.session import get_db
from app.services.audit import record_audit
from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(tags=["auth-and-admin"])


def _user_out(user: User) -> UserOut:
    return UserOut(
        user_id=user.user_id,
        workspace_id=user.workspace_id,
        email=user.email,
        role=user.role,
        active=user.active,
        created_at=user.created_at,
    )


@router.post("/auth/login", response_model=LoginResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> LoginResponse:
    """Authenticate user, enforce login rate limit, and issue revocable session."""
    client_ip = request.client.host if request.client else "unknown"
    rate_key = f"{client_ip}:{payload.email.lower()}"
    if not login_rate_limiter.check_and_record(rate_key):
        raise APIError(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "rate_limited",
            "Too many login attempts. Please try again later.",
        )

    user = (await db.execute(select(User).where(User.email == payload.email.lower()))).scalar_one_or_none()
    if not user or not verify_password(payload.password, user.password_hash):
        await record_audit(
            db,
            user_id=user.user_id if user else None,
            action="login_failed",
            target=payload.email.lower(),
            details={"ip": client_ip},
        )
        await db.commit()
        raise APIError(
            status.HTTP_401_UNAUTHORIZED,
            "invalid_credentials",
            "Invalid email or password.",
        )

    if not user.active:
        raise APIError(status.HTTP_403_FORBIDDEN, "user_disabled", "Account is disabled.")

    login_rate_limiter.reset(rate_key)
    settings = get_settings()
    raw_token = generate_session_token()
    session_id = str(uuid.uuid4())
    expires_at = dt.datetime.now(dt.UTC) + dt.timedelta(hours=settings.session_ttl_hours)

    sess = Session(
        session_id=session_id,
        user_id=user.user_id,
        token_hash=hash_token(raw_token),
        expires_at=expires_at,
    )
    db.add(sess)
    await record_audit(db, user_id=user.user_id, action="login_success", target=user.email)
    await db.commit()

    csrf_token = generate_csrf_token(session_id)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=settings.session_ttl_hours * 3600,
    )
    return LoginResponse(
        access_token=raw_token,
        csrf_token=csrf_token,
        expires_at=expires_at,
        user=_user_out(user),
    )


@router.post("/auth/logout")
async def logout(
    response: Response,
    pair: tuple[Session, User] = Depends(get_current_session_and_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Revoke current session and clear cookie."""
    sess, user = pair
    sess.revoked_at = dt.datetime.now(dt.UTC)
    await record_audit(db, user_id=user.user_id, action="logout", target=sess.session_id)
    await db.commit()
    response.delete_cookie(SESSION_COOKIE_NAME)
    return {"status": "logged_out"}


@router.get("/auth/me", response_model=UserOut)
async def get_me(user: User = Depends(get_current_user)) -> UserOut:
    """Return currently authenticated user profile."""
    return _user_out(user)


@router.get("/users")
async def list_users(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """List users in admin's workspace (Admin only)."""
    ws = admin.workspace_id
    total = (await db.execute(select(func.count(User.user_id)).where(User.workspace_id == ws))).scalar_one() or 0
    rows = (
        (
            await db.execute(
                select(User).where(User.workspace_id == ws).order_by(User.created_at).offset(offset).limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return {
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "items": [_user_out(u).model_dump() for u in rows],
    }


@router.post("/users", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: UserCreateRequest,
    admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    """Create a new user account in admin's workspace (Admin only)."""
    existing = (await db.execute(select(User).where(User.email == payload.email.lower()))).scalar_one_or_none()
    if existing:
        raise APIError(status.HTTP_409_CONFLICT, "email_exists", "Email already registered.")

    new_user = User(
        workspace_id=admin.workspace_id,
        email=payload.email.lower(),
        password_hash=hash_password(payload.password),
        role=payload.role,
        active=True,
    )
    db.add(new_user)
    await db.flush()
    await record_audit(
        db,
        workspace_id=admin.workspace_id,
        user_id=admin.user_id,
        action="user_created",
        target=new_user.email,
        details={"role": new_user.role.value},
    )
    await db.commit()
    await db.refresh(new_user)
    return _user_out(new_user)


@router.patch("/users/{user_id}", response_model=UserOut)
async def update_user(
    user_id: str,
    payload: UserUpdateRequest,
    admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    """Update user role or active status within admin's workspace (Admin only)."""
    target_user = (
        await db.execute(select(User).where(User.user_id == user_id, User.workspace_id == admin.workspace_id))
    ).scalar_one_or_none()
    if not target_user:
        raise APIError(status.HTTP_404_NOT_FOUND, "user_not_found", "User not found.")

    changes: dict[str, str | bool] = {}
    if payload.role is not None and payload.role != target_user.role:
        changes["role_from"] = target_user.role.value
        changes["role_to"] = payload.role.value
        target_user.role = payload.role
    if payload.active is not None and payload.active != target_user.active:
        changes["active"] = payload.active
        target_user.active = payload.active

    await record_audit(
        db,
        workspace_id=admin.workspace_id,
        user_id=admin.user_id,
        action="user_updated",
        target=target_user.email,
        details=changes,
    )
    await db.commit()
    await db.refresh(target_user)
    return _user_out(target_user)


@router.get("/audit-logs")
async def get_audit_logs(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Read paginated audit logs for admin's workspace (Admin only)."""
    ws = admin.workspace_id
    total = (await db.execute(select(func.count(AuditLog.log_id)).where(AuditLog.workspace_id == ws))).scalar_one() or 0
    rows = (
        (
            await db.execute(
                select(AuditLog)
                .where(AuditLog.workspace_id == ws)
                .order_by(desc(AuditLog.timestamp))
                .offset(offset)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return {
        "total": int(total),
        "limit": limit,
        "offset": offset,
        "items": [
            {
                "log_id": r.log_id,
                "user_id": r.user_id,
                "action": r.action,
                "target": r.target,
                "details": r.details_json,
                "timestamp": r.timestamp.isoformat(),
            }
            for r in rows
        ],
    }
