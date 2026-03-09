"""
API route definitions.

Single endpoint: POST /reward/decide
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request

from app.core.idempotency import IdempotencyCache
from app.models import RewardDecision, TransactionRequest

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post(
    "/reward/decide",
    response_model=RewardDecision,
    summary="Decide reward for a transaction",
    response_description="Reward decision with type, value, XP, and reason codes",
)
async def reward_decide(request: Request, body: TransactionRequest) -> RewardDecision:
    """
    Evaluate a transaction and return a deterministic reward decision.

    - Idempotent: duplicate (txn_id + user_id + merchant_id) returns cached response.
    - Enforces daily CAC cap per persona.
    - Applies persona multiplier to XP calculation.
    - Respects cooldown between rewards.
    """
    engine = request.app.state.engine
    idem_cache: IdempotencyCache = request.app.state.idem_cache

    # Idempotency check
    cached = idem_cache.get(body.txn_id, body.user_id, body.merchant_id)
    if cached is not None:
        logger.info(
            "Idempotent response for txn_id=%s user_id=%s", body.txn_id, body.user_id
        )
        # Inject IDEMPOTENT_RESPONSE reason code
        reason_codes = cached.get("reason_codes", [])
        if "IDEMPOTENT_RESPONSE" not in reason_codes:
            reason_codes = ["IDEMPOTENT_RESPONSE"] + reason_codes
            cached["reason_codes"] = reason_codes
        return RewardDecision(**cached)

    # Fresh decision
    try:
        decision = engine.decide(body)
    except Exception as exc:
        logger.exception("Engine error for txn_id=%s: %s", body.txn_id, exc)
        raise HTTPException(status_code=500, detail="Internal reward engine error") from exc

    # Persist for idempotency
    idem_cache.set(body.txn_id, body.user_id, body.merchant_id, decision.model_dump())

    return decision
