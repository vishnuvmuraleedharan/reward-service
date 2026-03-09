"""
Shared Pydantic models and domain types.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Request / Response
# ---------------------------------------------------------------------------

class TransactionRequest(BaseModel):
    txn_id: str = Field(..., description="Unique transaction identifier")
    user_id: str = Field(..., description="User identifier")
    merchant_id: str = Field(..., description="Merchant identifier")
    amount: float = Field(..., gt=0, description="Transaction amount in rupees")
    txn_type: str = Field(..., description="Transaction type, e.g. 'purchase'")
    ts: datetime = Field(..., description="Transaction timestamp (ISO-8601)")


class RewardDecision(BaseModel):
    decision_id: str = Field(..., description="Unique UUID for this decision")
    policy_version: str = Field(..., description="Policy version string")
    reward_type: str = Field(..., description="Type of reward: XP, CASHBACK, VOUCHER, …")
    reward_value: int = Field(..., description="Monetary or XP value of reward")
    xp: int = Field(..., description="XP awarded in this decision")
    reason_codes: list[str] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Config model (populated from policy.yaml at startup)
# ---------------------------------------------------------------------------

class PolicyConfig(BaseModel):
    policy_version: str
    xp_per_rupee: float
    max_xp_per_txn: int
    persona_multipliers: dict[str, float]
    daily_cac_cap: dict[str, float]
    prefer_xp_mode: bool
    reward_type_weights: dict[str, float]
    cooldown_seconds: int
    idempotency_ttl_seconds: int = 86400
    cac_ttl_seconds: int = 86400
