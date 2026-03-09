"""
Reward Decision Engine.

All reward logic lives here: persona lookup, XP calculation,
reward-type selection, CAC cap enforcement, cooldown check,
and reason-code assembly.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from app.cache.store import CacheStore
from app.core.cac import CACTracker
from app.models import PolicyConfig, RewardDecision, TransactionRequest

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Key helpers
# ---------------------------------------------------------------------------

def _persona_key(user_id: str) -> str:
    return f"persona:{user_id}"


def _last_reward_key(user_id: str) -> str:
    return f"last_reward:{user_id}"


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class RewardEngine:
    """
    Deterministic reward decision engine.

    Loaded once at startup with an immutable PolicyConfig and persona map.
    """

    def __init__(
        self,
        policy: PolicyConfig,
        personas: dict[str, str],
        cache: CacheStore,
    ) -> None:
        self._policy = policy
        self._personas = personas
        self._cache = cache
        self._cac = CACTracker(cache, policy)

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def decide(self, req: TransactionRequest) -> RewardDecision:
        """Compute a full reward decision for the given transaction."""
        reason_codes: list[str] = []

        # 1. Resolve persona
        persona = self._resolve_persona(req.user_id)
        if persona == "POWER":
            reason_codes.append("POWER_MULTIPLIER")
        elif persona == "NEW":
            reason_codes.append("NEW_USER_BONUS")

        # 2. Check cooldown
        cooldown_active = self._check_cooldown(req.user_id)
        if cooldown_active:
            reason_codes.append("COOLDOWN_ACTIVE")

        # 3. Compute XP (regardless of reward type)
        multiplier = self._policy.persona_multipliers.get(persona, 1.0)
        xp = self._compute_xp(req.amount, multiplier)

        # 4. Determine reward type
        reward_type, type_reason = self._select_reward_type(req.user_id, persona, req.amount)
        if type_reason:
            reason_codes.append(type_reason)

        # 5. Compute reward value
        reward_value = xp

        if reward_type != "XP":
            # Monetary reward: raw amount (policy can adjust 1:1)
            reward_value = int(req.amount)

        # 6. Update CAC tracker for monetary rewards
        if reward_type != "XP":
            self._cac.record(req.user_id, req.amount)

        # 7. Update cooldown timestamp
        self._update_cooldown(req.user_id, req.ts)

        # Build and return decision
        from app.core.idempotency import build_decision_id
        decision_id = build_decision_id()

        return RewardDecision(
            decision_id=decision_id,
            policy_version=self._policy.policy_version,
            reward_type=reward_type,
            reward_value=reward_value,
            xp=xp,
            reason_codes=sorted(set(reason_codes)),
            meta={
                "persona": persona,
                "multiplier": multiplier,
                "cooldown_active": cooldown_active,
                "cache_backend": self._cache.backend,
            },
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _resolve_persona(self, user_id: str) -> str:
        """Return persona for user_id; cache result; default = RETURNING."""
        key = _persona_key(user_id)
        cached = self._cache.get(key)
        if cached:
            return cached

        persona = self._personas.get(user_id, "RETURNING")
        # Cache persona for 24 h
        self._cache.set(key, persona, ttl_seconds=86400)
        return persona

    def _compute_xp(self, amount: float, multiplier: float) -> int:
        """
        xp = min(amount * xp_per_rupee * multiplier, max_xp_per_txn)
        Returns an integer.
        """
        raw = amount * self._policy.xp_per_rupee * multiplier
        capped = min(raw, self._policy.max_xp_per_txn)
        return int(capped)

    def _select_reward_type(
        self, user_id: str, persona: str, amount: float
    ) -> tuple[str, str]:
        """
        Returns (reward_type, reason_code_or_empty).

        Decision order:
          1. If prefer_xp_mode → XP
          2. If CAC cap exceeded → XP
          3. Otherwise → deterministic selection from weights keyed by user_id
        """
        if self._policy.prefer_xp_mode:
            return "XP", "XP_MODE_PREFERRED"

        # Check CAC cap
        if self._cac.would_exceed(user_id, persona, amount):
            return "XP", "CAC_CAP_EXCEEDED"

        # Deterministic reward type selection (no randomness)
        reward_type = self._deterministic_reward_type(user_id)
        return reward_type, ""

    def _deterministic_reward_type(self, user_id: str) -> str:
        """
        Pick reward type deterministically using user_id hash + weights.
        Weights define cumulative probability buckets.
        """
        weights: dict[str, float] = self._policy.reward_type_weights
        # Build ordered (type, cumulative_threshold) list
        ordered = sorted(weights.items())  # alphabetic for stability
        total = sum(w for _, w in ordered)

        # Normalise
        buckets: list[tuple[str, float]] = []
        cumulative = 0.0
        for rtype, w in ordered:
            cumulative += w / total
            buckets.append((rtype, cumulative))

        # Map user_id to [0, 1) deterministically
        h = hash(user_id) & 0xFFFFFFFF  # positive 32-bit
        position = h / 0x100000000

        for rtype, threshold in buckets:
            if position < threshold:
                return rtype

        return buckets[-1][0]  # fallback

    def _check_cooldown(self, user_id: str) -> bool:
        """Return True if user is within cooldown period."""
        key = _last_reward_key(user_id)
        raw = self._cache.get(key)
        if raw is None:
            return False
        try:
            last_ts = float(raw)
        except ValueError:
            return False
        import time
        elapsed = time.time() - last_ts
        return elapsed < self._policy.cooldown_seconds

    def _update_cooldown(self, user_id: str, ts: datetime) -> None:
        """Record the reward timestamp for cooldown tracking."""
        import time
        key = _last_reward_key(user_id)
        # Store epoch seconds; TTL slightly longer than cooldown
        ttl = max(self._policy.cooldown_seconds * 2, 120)
        self._cache.set(key, str(time.time()), ttl_seconds=ttl)
