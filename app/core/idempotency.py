"""
Idempotency layer.

Key  = idem:{txn_id}:{user_id}:{merchant_id}
Value = full JSON response
TTL  = configurable (default 24 h)
"""

from __future__ import annotations

import uuid
from typing import Optional

from app.cache.store import CacheStore


def build_decision_id() -> str:
    """Generate a new unique decision UUID."""
    return str(uuid.uuid4())


def idempotency_key(txn_id: str, user_id: str, merchant_id: str) -> str:
    return f"idem:{txn_id}:{user_id}:{merchant_id}"


class IdempotencyCache:
    """
    Wraps the shared CacheStore to provide typed get/set
    for idempotency records.
    """

    def __init__(self, cache: CacheStore, ttl_seconds: int = 86400) -> None:
        self._cache = cache
        self._ttl = ttl_seconds

    def get(self, txn_id: str, user_id: str, merchant_id: str) -> Optional[dict]:
        key = idempotency_key(txn_id, user_id, merchant_id)
        return self._cache.get_json(key)

    def set(self, txn_id: str, user_id: str, merchant_id: str, response: dict) -> None:
        key = idempotency_key(txn_id, user_id, merchant_id)
        # Stamp the response with idempotency metadata
        response_copy = dict(response)
        if "IDEMPOTENT_RESPONSE" not in response_copy.get("reason_codes", []):
            pass
        self._cache.set_json(key, response_copy, ttl_seconds=self._ttl)
