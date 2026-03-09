"""
Cache layer: tries Redis first, falls back to in-memory dict.
No crash if Redis is unavailable.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# In-memory fallback store
# ---------------------------------------------------------------------------

class _InMemoryStore:
    """Thread-safe-enough in-process dict with TTL support."""

    def __init__(self) -> None:
        self._data: dict[str, tuple[str, float]] = {}  # key -> (value, expires_at)

    def get(self, key: str) -> Optional[str]:
        entry = self._data.get(key)
        if entry is None:
            return None
        value, expires_at = entry
        if expires_at != -1 and time.time() > expires_at:
            del self._data[key]
            return None
        return value

    def set(self, key: str, value: str, ttl_seconds: int = -1) -> None:
        expires_at = (time.time() + ttl_seconds) if ttl_seconds > 0 else -1
        self._data[key] = (value, expires_at)

    def incrbyfloat(self, key: str, amount: float, ttl_seconds: int = -1) -> float:
        raw = self.get(key)
        current = float(raw) if raw is not None else 0.0
        new_value = current + amount
        self.set(key, str(new_value), ttl_seconds)
        return new_value

    def delete(self, key: str) -> None:
        self._data.pop(key, None)


# ---------------------------------------------------------------------------
# Unified cache client
# ---------------------------------------------------------------------------

class CacheStore:
    """
    Abstraction over Redis (preferred) or in-memory fallback.
    Instantiate once at app startup.
    """

    def __init__(self, redis_url: str = "redis://localhost:6379") -> None:
        self._redis: Any = None
        self._memory = _InMemoryStore()
        self._using_redis = False
        self._connect(redis_url)

    def _connect(self, redis_url: str) -> None:
        try:
            import redis  # type: ignore

            client = redis.Redis.from_url(redis_url, socket_connect_timeout=1, socket_timeout=1)
            client.ping()
            self._redis = client
            self._using_redis = True
            logger.info("CacheStore: connected to Redis at %s", redis_url)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "CacheStore: Redis unavailable (%s). Falling back to in-memory cache.", exc
            )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def backend(self) -> str:
        return "redis" if self._using_redis else "memory"

    def get(self, key: str) -> Optional[str]:
        if self._using_redis:
            try:
                raw = self._redis.get(key)
                return raw.decode() if isinstance(raw, bytes) else raw
            except Exception as exc:  # noqa: BLE001
                logger.warning("Redis GET failed (%s), using memory fallback", exc)
                self._using_redis = False
        return self._memory.get(key)

    def set(self, key: str, value: str, ttl_seconds: int = 86400) -> None:
        if self._using_redis:
            try:
                self._redis.setex(key, ttl_seconds, value)
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning("Redis SET failed (%s), using memory fallback", exc)
                self._using_redis = False
        self._memory.set(key, value, ttl_seconds)

    def get_json(self, key: str) -> Optional[Any]:
        raw = self.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return None

    def set_json(self, key: str, value: Any, ttl_seconds: int = 86400) -> None:
        self.set(key, json.dumps(value), ttl_seconds)

    def incrbyfloat(self, key: str, amount: float, ttl_seconds: int = 86400) -> float:
        if self._using_redis:
            try:
                pipe = self._redis.pipeline()
                pipe.incrbyfloat(key, amount)
                pipe.expire(key, ttl_seconds)
                results = pipe.execute()
                return float(results[0])
            except Exception as exc:  # noqa: BLE001
                logger.warning("Redis INCRBYFLOAT failed (%s), using memory fallback", exc)
                self._using_redis = False
        return self._memory.incrbyfloat(key, amount, ttl_seconds)

    def delete(self, key: str) -> None:
        if self._using_redis:
            try:
                self._redis.delete(key)
                return
            except Exception as exc:  # noqa: BLE001
                logger.warning("Redis DELETE failed (%s), using memory fallback", exc)
                self._using_redis = False
        self._memory.delete(key)


# ---------------------------------------------------------------------------
# Module-level singleton (initialised in main.py lifespan)
# ---------------------------------------------------------------------------

_store: Optional[CacheStore] = None


def get_store() -> CacheStore:
    if _store is None:
        raise RuntimeError("CacheStore not initialised. Call init_store() first.")
    return _store


def init_store(redis_url: str = "redis://localhost:6379") -> CacheStore:
    global _store
    _store = CacheStore(redis_url)
    return _store
