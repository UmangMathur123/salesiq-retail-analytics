"""Audit logging service for security and MLOps actions (FR-04)."""

from typing import Any

from app.db.models import AuditLog
from sqlalchemy.ext.asyncio import AsyncSession


async def record_audit(
    db: AsyncSession,
    *,
    user_id: str | None,
    action: str,
    target: str,
    details: dict[str, Any] | None = None,
    workspace_id: str = "default",
) -> AuditLog:
    """Append an immutable audit log entry inside the current DB session."""
    entry = AuditLog(
        workspace_id=workspace_id,
        user_id=user_id,
        action=action,
        target=target,
        details_json=details,
    )
    db.add(entry)
    await db.flush()
    return entry
