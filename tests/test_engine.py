"""
Unit tests for the Reward Decision Engine.

Covers:
  - XP formula correctness (with and without cap)
  - Persona multiplier application
  - Idempotency (same request returns same response)
  - CAC cap blocking monetary rewards
  - Cooldown reason code
  - prefer_xp_mode flag
  - NEW_USER_BONUS and POWER_MULTIPLIER reason codes
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from app.cache.store import CacheStore, _InMemoryStore
from app.core.cac import CACTracker
from app.core.engine import RewardEngine
from app.core.idempotency import IdempotencyCache, idempotency_key
from app.models import PolicyConfig, RewardDecision, TransactionRequest


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_policy(**overrides: Any) -> PolicyConfig:
    defaults = dict(
        policy_version="v1.0",
        xp_per_rupee=0.2,
        max_xp_per_txn=500,
        persona_multipliers={"NEW": 1.5, "RETURNING": 1.0, "POWER": 2.0},
        daily_cac_cap={"NEW": 200.0, "RETURNING": 150.0, "POWER": 300.0},
        prefer_xp_mode=False,
        reward_type_weights={"XP": 1.0},
        cooldown_seconds=60,
        idempotency_ttl_seconds=86400,
        cac_ttl_seconds=86400,
    )
    defaults.update(overrides)
    return PolicyConfig(**defaults)


def _make_cache() -> CacheStore:
    """Return a CacheStore that uses in-memory backend (no Redis needed)."""
    cache = CacheStore.__new__(CacheStore)
    cache._redis = None
    cache._memory = _InMemoryStore()
    cache._using_redis = False
    return cache


def _make_engine(
    policy: PolicyConfig | None = None,
    personas: dict[str, str] | None = None,
    cache: CacheStore | None = None,
) -> RewardEngine:
    return RewardEngine(
        policy=policy or _make_policy(),
        personas=personas or {"U1": "POWER", "U2": "NEW", "U3": "RETURNING"},
        cache=cache or _make_cache(),
    )


def _make_req(**overrides: Any) -> TransactionRequest:
    defaults = dict(
        txn_id="T1",
        user_id="U1",
        merchant_id="M1",
        amount=500.0,
        txn_type="purchase",
        ts=datetime(2024, 1, 1, 10, 0, 0, tzinfo=timezone.utc),
    )
    defaults.update(overrides)
    return TransactionRequest(**defaults)


# ---------------------------------------------------------------------------
# 1. XP Formula correctness
# ---------------------------------------------------------------------------

class TestXPFormula:
    def test_basic_xp_power_user(self) -> None:
        """POWER user: xp = min(500 * 0.2 * 2.0, 500) = min(200, 500) = 200"""
        engine = _make_engine()
        dec = engine.decide(_make_req(user_id="U1", amount=500.0))
        assert dec.xp == 200

    def test_basic_xp_returning_user(self) -> None:
        """RETURNING user: xp = min(500 * 0.2 * 1.0, 500) = min(100, 500) = 100"""
        engine = _make_engine()
        dec = engine.decide(_make_req(user_id="U3", amount=500.0))
        assert dec.xp == 100

    def test_basic_xp_new_user(self) -> None:
        """NEW user: xp = min(500 * 0.2 * 1.5, 500) = min(150, 500) = 150"""
        engine = _make_engine()
        dec = engine.decide(_make_req(user_id="U2", amount=500.0))
        assert dec.xp == 150

    def test_xp_capped_at_max(self) -> None:
        """Large amount should be capped at max_xp_per_txn=500."""
        engine = _make_engine()
        # POWER user: 10000 * 0.2 * 2.0 = 4000 > 500 → capped at 500
        dec = engine.decide(_make_req(user_id="U1", amount=10_000.0))
        assert dec.xp == 500

    def test_xp_not_capped_small_amount(self) -> None:
        """Small amount should not be capped."""
        engine = _make_engine()
        # RETURNING: 100 * 0.2 * 1.0 = 20 < 500
        dec = engine.decide(_make_req(user_id="U3", amount=100.0))
        assert dec.xp == 20

    def test_xp_formula_fractional_amount(self) -> None:
        """Fractional rupee amounts should be handled (result truncated to int)."""
        engine = _make_engine()
        # RETURNING: 33.3 * 0.2 * 1.0 = 6.66 → int = 6
        dec = engine.decide(_make_req(user_id="U3", amount=33.3))
        assert dec.xp == 6

    def test_custom_xp_per_rupee(self) -> None:
        """Changing xp_per_rupee should affect result."""
        policy = _make_policy(xp_per_rupee=1.0)
        engine = _make_engine(policy=policy)
        # RETURNING: 100 * 1.0 * 1.0 = 100
        dec = engine.decide(_make_req(user_id="U3", amount=100.0))
        assert dec.xp == 100

    def test_custom_max_xp(self) -> None:
        """Changing max_xp_per_txn should cap correctly."""
        policy = _make_policy(max_xp_per_txn=50)
        engine = _make_engine(policy=policy)
        # RETURNING: 500 * 0.2 * 1.0 = 100 > 50 → capped at 50
        dec = engine.decide(_make_req(user_id="U3", amount=500.0))
        assert dec.xp == 50


# ---------------------------------------------------------------------------
# 2. Persona multiplier
# ---------------------------------------------------------------------------

class TestPersonaMultiplier:
    def test_power_multiplier_applied(self) -> None:
        engine = _make_engine()
        dec = engine.decide(_make_req(user_id="U1", amount=100.0))
        assert dec.meta["multiplier"] == 2.0
        assert dec.meta["persona"] == "POWER"
        assert "POWER_MULTIPLIER" in dec.reason_codes

    def test_new_multiplier_applied(self) -> None:
        engine = _make_engine()
        dec = engine.decide(_make_req(user_id="U2", amount=100.0))
        assert dec.meta["multiplier"] == 1.5
        assert dec.meta["persona"] == "NEW"
        assert "NEW_USER_BONUS" in dec.reason_codes

    def test_returning_multiplier_applied(self) -> None:
        engine = _make_engine()
        dec = engine.decide(_make_req(user_id="U3", amount=100.0))
        assert dec.meta["multiplier"] == 1.0
        assert dec.meta["persona"] == "RETURNING"

    def test_unknown_user_defaults_to_returning(self) -> None:
        engine = _make_engine()
        dec = engine.decide(_make_req(user_id="U_UNKNOWN_XYZ", amount=100.0))
        assert dec.meta["persona"] == "RETURNING"
        assert dec.meta["multiplier"] == 1.0

    def test_persona_cached(self) -> None:
        """Second call for same user should use cached persona."""
        cache = _make_cache()
        engine = _make_engine(cache=cache)
        dec1 = engine.decide(_make_req(user_id="U1"))
        dec2 = engine.decide(_make_req(user_id="U1", txn_id="T2"))
        assert dec1.meta["persona"] == dec2.meta["persona"] == "POWER"


# ---------------------------------------------------------------------------
# 3. Idempotency
# ---------------------------------------------------------------------------

class TestIdempotency:
    def test_same_request_returns_same_decision_id(self) -> None:
        """Same txn_id+user_id+merchant_id → same decision_id from cache."""
        cache = _make_cache()
        idem = IdempotencyCache(cache=cache, ttl_seconds=86400)
        engine = _make_engine(cache=cache)

        req = _make_req()
        dec1 = engine.decide(req)
        idem.set(req.txn_id, req.user_id, req.merchant_id, dec1.model_dump())

        cached = idem.get(req.txn_id, req.user_id, req.merchant_id)
        assert cached is not None
        assert cached["decision_id"] == dec1.decision_id

    def test_different_txn_id_gets_new_decision(self) -> None:
        cache = _make_cache()
        idem = IdempotencyCache(cache=cache)
        engine = _make_engine(cache=cache)

        dec1 = engine.decide(_make_req(txn_id="T1"))
        idem.set("T1", "U1", "M1", dec1.model_dump())

        dec2 = engine.decide(_make_req(txn_id="T2"))
        idem.set("T2", "U1", "M1", dec2.model_dump())

        assert dec1.decision_id != dec2.decision_id

    def test_idempotency_key_format(self) -> None:
        assert idempotency_key("T1", "U1", "M1") == "idem:T1:U1:M1"

    def test_cache_miss_returns_none(self) -> None:
        cache = _make_cache()
        idem = IdempotencyCache(cache=cache)
        assert idem.get("TX_MISS", "U1", "M1") is None

    def test_idempotency_reason_code_added_on_hit(self) -> None:
        """Simulates the route layer adding IDEMPOTENT_RESPONSE reason code."""
        cache = _make_cache()
        idem = IdempotencyCache(cache=cache)
        engine = _make_engine(cache=cache)

        req = _make_req()
        dec = engine.decide(req)
        idem.set(req.txn_id, req.user_id, req.merchant_id, dec.model_dump())

        cached = idem.get(req.txn_id, req.user_id, req.merchant_id)
        assert cached is not None

        # Simulate route-layer injection
        reason_codes = cached.get("reason_codes", [])
        if "IDEMPOTENT_RESPONSE" not in reason_codes:
            reason_codes = ["IDEMPOTENT_RESPONSE"] + reason_codes
            cached["reason_codes"] = reason_codes

        assert "IDEMPOTENT_RESPONSE" in cached["reason_codes"]


# ---------------------------------------------------------------------------
# 4. CAC cap
# ---------------------------------------------------------------------------

class TestCACCap:
    def test_cac_cap_exceeded_forces_xp(self) -> None:
        """After cap is exceeded, reward_type should be XP."""
        policy = _make_policy(
            prefer_xp_mode=False,
            reward_type_weights={"CASHBACK": 1.0},  # would be CASHBACK without cap
            daily_cac_cap={"NEW": 10.0, "RETURNING": 10.0, "POWER": 10.0},
        )
        cache = _make_cache()
        engine = _make_engine(policy=policy, cache=cache)

        # First request: amount=5 is within cap
        dec1 = engine.decide(_make_req(user_id="U3", txn_id="T1", amount=5.0))
        # Second request: amount=50 exceeds cap
        dec2 = engine.decide(_make_req(user_id="U3", txn_id="T2", amount=50.0))

        assert "CAC_CAP_EXCEEDED" in dec2.reason_codes
        assert dec2.reward_type == "XP"

    def test_within_cap_allows_monetary(self) -> None:
        """When spend is within cap, monetary reward can be granted."""
        policy = _make_policy(
            prefer_xp_mode=False,
            reward_type_weights={"CASHBACK": 1.0},
            daily_cac_cap={"NEW": 200.0, "RETURNING": 200.0, "POWER": 500.0},
        )
        engine = _make_engine(policy=policy)
        dec = engine.decide(_make_req(user_id="U3", txn_id="T1", amount=50.0))
        # CASHBACK should be selected (weight=1.0, within cap)
        assert dec.reward_type == "CASHBACK"
        assert "CAC_CAP_EXCEEDED" not in dec.reason_codes

    def test_cac_tracker_records_spend(self) -> None:
        cache = _make_cache()
        policy = _make_policy()
        tracker = CACTracker(cache=cache, policy=policy)

        tracker.record("U_TEST", 100.0)
        assert tracker.get_spend("U_TEST") == pytest.approx(100.0)

        tracker.record("U_TEST", 50.0)
        assert tracker.get_spend("U_TEST") == pytest.approx(150.0)

    def test_cac_would_exceed(self) -> None:
        cache = _make_cache()
        policy = _make_policy(daily_cac_cap={"RETURNING": 100.0})
        tracker = CACTracker(cache=cache, policy=policy)

        tracker.record("U_CHECK", 90.0)
        assert tracker.would_exceed("U_CHECK", "RETURNING", 20.0) is True
        assert tracker.would_exceed("U_CHECK", "RETURNING", 5.0) is False

    def test_zero_cap_always_blocks(self) -> None:
        cache = _make_cache()
        policy = _make_policy(daily_cac_cap={"RETURNING": 0.0})
        tracker = CACTracker(cache=cache, policy=policy)
        assert tracker.would_exceed("U_BLOCK", "RETURNING", 1.0) is True


# ---------------------------------------------------------------------------
# 5. prefer_xp_mode
# ---------------------------------------------------------------------------

class TestPreferXPMode:
    def test_prefer_xp_mode_forces_xp(self) -> None:
        policy = _make_policy(
            prefer_xp_mode=True,
            reward_type_weights={"CASHBACK": 1.0},
        )
        engine = _make_engine(policy=policy)
        dec = engine.decide(_make_req())
        assert dec.reward_type == "XP"
        assert "XP_MODE_PREFERRED" in dec.reason_codes

    def test_prefer_xp_false_uses_weights(self) -> None:
        policy = _make_policy(
            prefer_xp_mode=False,
            reward_type_weights={"CASHBACK": 1.0},
            daily_cac_cap={"POWER": 999999.0},
        )
        engine = _make_engine(policy=policy)
        dec = engine.decide(_make_req())
        assert dec.reward_type == "CASHBACK"


# ---------------------------------------------------------------------------
# 6. Cooldown
# ---------------------------------------------------------------------------

class TestCooldown:
    def test_cooldown_reason_code_present_on_second_call(self) -> None:
        policy = _make_policy(cooldown_seconds=9999)  # effectively always active
        cache = _make_cache()
        engine = _make_engine(policy=policy, cache=cache)

        # First call sets cooldown timestamp
        engine.decide(_make_req(txn_id="T1"))
        # Second call should detect cooldown
        dec2 = engine.decide(_make_req(txn_id="T2"))
        assert "COOLDOWN_ACTIVE" in dec2.reason_codes

    def test_no_cooldown_on_first_call(self) -> None:
        policy = _make_policy(cooldown_seconds=9999)
        cache = _make_cache()
        engine = _make_engine(policy=policy, cache=cache)
        dec = engine.decide(_make_req(txn_id="T1"))
        assert "COOLDOWN_ACTIVE" not in dec.reason_codes


# ---------------------------------------------------------------------------
# 7. Policy version propagated
# ---------------------------------------------------------------------------

class TestPolicyVersion:
    def test_policy_version_in_response(self) -> None:
        engine = _make_engine()
        dec = engine.decide(_make_req())
        assert dec.policy_version == "v1.0"


# ---------------------------------------------------------------------------
# 8. In-memory store TTL
# ---------------------------------------------------------------------------

class TestInMemoryStoreTTL:
    def test_ttl_expiry(self) -> None:
        store = _InMemoryStore()
        store.set("k", "v", ttl_seconds=1)
        assert store.get("k") == "v"
        time.sleep(1.1)
        assert store.get("k") is None

    def test_no_ttl_never_expires(self) -> None:
        store = _InMemoryStore()
        store.set("k", "v", ttl_seconds=-1)
        assert store.get("k") == "v"

    def test_incrbyfloat(self) -> None:
        store = _InMemoryStore()
        v1 = store.incrbyfloat("counter", 10.5)
        v2 = store.incrbyfloat("counter", 5.0)
        assert v1 == pytest.approx(10.5)
        assert v2 == pytest.approx(15.5)
