"""Redis cache and queue client with graceful fallback (NFR-04)."""

import json
from typing import Any

import redis.asyncio as aioredis
from app.core.config import get_settings
from app.core.logging import get_logger
from redis import Redis

logger = get_logger(__name__)

QUEUE_KEY = "ssip:jobs:queue"


class CacheService:
    """Async Redis cache wrapper that never crashes API reads if Redis is down."""

    def __init__(self) -> None:
        self._client: aioredis.Redis | None = None

    def _get_client(self) -> aioredis.Redis:
        if self._client is None:
            self._client = aioredis.from_url(
                get_settings().redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=1.0,
                socket_timeout=1.0,
            )
        return self._client

    @staticmethod
    def build_key(prefix: str, forecast_run_id: str, *parts: Any) -> str:
        """Build a cache key that always embeds forecast_run_id (SRS Sec 8)."""
        suffix = ":".join(str(p) for p in parts if p is not None and p != "")
        base = f"ssip:{prefix}:run={forecast_run_id}"
        return f"{base}:{suffix}" if suffix else base

    async def get_json(self, key: str) -> Any | None:
        """Return cached JSON value or None if missing or Redis unavailable."""
        try:
            raw = await self._get_client().get(key)
            return json.loads(raw) if raw is not None else None
        except Exception as exc:  # noqa: BLE001
            logger.warning("redis_cache_read_fallback", key=key, error=str(exc))
            return None

    async def set_json(self, key: str, value: Any, ttl_seconds: int | None = None) -> bool:
        """Store JSON value in Redis with mandatory TTL."""
        ttl = ttl_seconds or get_settings().cache_ttl_seconds
        try:
            await self._get_client().set(key, json.dumps(value, default=str), ex=ttl)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("redis_cache_write_skipped", key=key, error=str(exc))
            return False

    async def enqueue_job(self, job_id: str) -> bool:
        """Push a job ID onto the Redis worker queue. Returns False if Redis is unreachable."""
        try:
            await self._get_client().rpush(QUEUE_KEY, job_id)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error("redis_queue_unavailable", job_id=job_id, error=str(exc))
            return False

    async def ping(self) -> bool:
        """Check whether Redis is reachable."""
        try:
            return bool(await self._get_client().ping())
        except Exception:  # noqa: BLE001
            return False


cache_service = CacheService()


def pop_job_sync(timeout: int = 2) -> str | None:
    """Blocking pop used by the background worker process."""
    client = Redis.from_url(
        get_settings().redis_url,
        encoding="utf-8",
        decode_responses=True,
        socket_connect_timeout=2.0,
    )
    item = client.blpop(QUEUE_KEY, timeout=timeout)
    return item[1] if item else None
