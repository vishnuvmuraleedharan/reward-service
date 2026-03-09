"""
FastAPI application entry point.
Responsibilities:
  - Load policy.yaml once at startup (PolicyConfig)
  - Load personas.json once at startup
  - Initialise CacheStore (Redis → in-memory fallback)
  - Wire RewardEngine, IdempotencyCache onto app.state
  - Mount API router
"""

from __future__ import annotations

import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import yaml
from fastapi import FastAPI

from app.cache.store import init_store
from app.core.cac import CACTracker
from app.core.engine import RewardEngine
from app.core.idempotency import IdempotencyCache
from app.models import PolicyConfig

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).parent
POLICY_PATH = BASE_DIR / "config" / "policy.yaml"
PERSONAS_PATH = BASE_DIR / "data" / "personas.json"

# ---------------------------------------------------------------------------
# Startup helpers
# ---------------------------------------------------------------------------


def _load_policy() -> PolicyConfig:
    with POLICY_PATH.open() as f:
        raw = yaml.safe_load(f)
    config = PolicyConfig(**raw)
    logger.info("Policy loaded: version=%s", config.policy_version)
    return config


def _load_personas() -> dict[str, str]:
    with PERSONAS_PATH.open() as f:
        data: dict[str, str] = json.load(f)
    logger.info("Personas loaded: %d entries", len(data))
    return data


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Startup
    redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379")

    policy = _load_policy()
    personas = _load_personas()
    cache = init_store(redis_url)

    engine = RewardEngine(policy=policy, personas=personas, cache=cache)
    idem_cache = IdempotencyCache(cache=cache, ttl_seconds=policy.idempotency_ttl_seconds)

    app.state.engine = engine
    app.state.idem_cache = idem_cache
    app.state.policy = policy
    app.state.cache = cache

    logger.info(
        "RewardService started | cache_backend=%s | policy=%s",
        cache.backend,
        policy.policy_version,
    )

    yield

    # Shutdown
    logger.info("RewardService shutting down.")


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Reward Decision Microservice",
    description=(
        "Deterministic, idempotent reward decision engine with persona-based XP, "
        "daily CAC cap enforcement, and Redis/in-memory caching."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

from app.api.routes import router

app.include_router(router)


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------


@app.get("/health", tags=["ops"])
async def health() -> dict:
    return {
        "status": "ok",
        "policy_version": app.state.policy.policy_version,
        "cache_backend": app.state.cache.backend,
    }


# ---------------------------------------------------------------------------
# Dev runner
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=False, workers=1)
