"""Database engine, session factories, and initialization helpers."""

from collections.abc import AsyncGenerator
from pathlib import Path

from app.core.config import get_settings
from app.db.models import Base, Workspace
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

_settings = get_settings()

if _settings.database_url.startswith("sqlite"):
    Path("data").mkdir(parents=True, exist_ok=True)

async_engine = create_async_engine(
    _settings.database_url,
    echo=False,
    pool_pre_ping=True,
)

AsyncSessionLocal = async_sessionmaker(
    bind=async_engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

sync_engine = create_engine(
    _settings.sync_database_url,
    echo=False,
    pool_pre_ping=True,
)

SyncSessionLocal = sessionmaker(bind=sync_engine, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Yield an async database session per request."""
    async with AsyncSessionLocal() as session:
        yield session


async def init_db_async() -> None:
    """Create all tables and ensure default workspace exists."""
    async with async_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with AsyncSessionLocal() as session:
        existing = (
            await session.execute(select(Workspace).where(Workspace.workspace_id == "default"))
        ).scalar_one_or_none()
        if not existing:
            session.add(Workspace(workspace_id="default", name="Default Business", slug="default"))
            await session.commit()


def init_db_sync() -> None:
    """Create all tables synchronously and ensure default workspace exists."""
    Base.metadata.create_all(bind=sync_engine)
    with SyncSessionLocal() as session:
        existing = session.execute(select(Workspace).where(Workspace.workspace_id == "default")).scalar_one_or_none()
        if not existing:
            session.add(Workspace(workspace_id="default", name="Default Business", slug="default"))
            session.commit()
