"""
Daily CAC (Customer Acquisition Cost) Cap tracker.

Tracks total monetary reward spend per user per calendar day.
Cache key: cac:{user_id}:{YYYY-MM-DD}
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from app.cache.store import CacheStore
from app.models import PolicyConfig


def _cac_key(user_id: str, day: date) -> str:
    return f"cac:{user_id}:{day.isoformat()}"


class CACTracker:
    """
    Records and checks daily monetary reward spend per user.
    """

    def __init__(self, cache: CacheStore, policy: PolicyConfig) -> None:
        self._cache = cache
        self._policy = policy

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _today(self) -> date:
        return datetime.now(tz=timezone.utc).date()

    def _cap_for(self, persona: str) -> float:
        return self._policy.daily_cac_cap.get(persona, 0.0)

    def _current_spend(self, user_id: str) -> float:
        key = _cac_key(user_id, self._today())
        raw = self._cache.get(key)
        if raw is None:
            return 0.0
        try:
            return float(raw)
        except ValueError:
            return 0.0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def would_exceed(self, user_id: str, persona: str, amount: float) -> bool:
        """Return True if granting a monetary reward of `amount` would exceed the daily cap."""
        cap = self._cap_for(persona)
        if cap <= 0:
            return True  # no cap means block all monetary rewards
        current = self._current_spend(user_id)
        return (current + amount) > cap

    def record(self, user_id: str, amount: float) -> float:
        """
        Add `amount` to today's spend for user_id.
        Returns the new total spend.
        """
        key = _cac_key(user_id, self._today())
        # TTL = remainder of the day + buffer (use 26 h to be safe)
        new_total = self._cache.incrbyfloat(key, amount, ttl_seconds=93600)
        return new_total

    def get_spend(self, user_id: str) -> float:
        """Return current day's spend for user_id (read-only)."""
        return self._current_spend(user_id)
