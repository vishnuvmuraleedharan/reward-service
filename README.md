# Reward Decision Microservice

A production-quality, deterministic, idempotent reward decision engine built with FastAPI.

---

## Architecture Overview

```
POST /reward/decide
        │
        ▼
 Idempotency Check ──hit──► Return cached response (+ IDEMPOTENT_RESPONSE code)
        │ miss
        ▼
 Persona Resolution  (personas.json → fallback RETURNING)
        │
        ▼
 Cooldown Check  (last_reward:{user_id} in cache)
        │
        ▼
 XP Calculation  min(amount × xp_per_rupee × multiplier, max_xp_per_txn)
        │
        ▼
 Reward Type Selection
    ├─ prefer_xp_mode=true  → XP
    ├─ CAC cap exceeded     → XP  (+CAC_CAP_EXCEEDED)
    └─ Otherwise            → deterministic hash over reward_type_weights
        │
        ▼
 CAC Recording (if monetary reward)
        │
        ▼
 Store in Idempotency Cache
        │
        ▼
 Return RewardDecision JSON
```

---

## Setup

### Prerequisites

- Python 3.11+
- (Optional) Redis 6+ for distributed caching

### Install dependencies

```bash
cd reward-service
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

---

## Running the Service

### Without Redis (in-memory cache)

The service automatically falls back to an in-memory dict if Redis is unreachable. No configuration change needed.

```bash
cd reward-service
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

You will see a log line:
```
CacheStore: Redis unavailable (...). Falling back to in-memory cache.
```

### With Redis

Start Redis locally:
```bash
docker run -d -p 6379:6379 redis:7
```

Then start the service:
```bash
REDIS_URL=redis://localhost:6379 uvicorn app.main:app --host 0.0.0.0 --port 8000
```

You will see:
```
CacheStore: connected to Redis at redis://localhost:6379
```

### Custom Redis URL via environment variable

```bash
export REDIS_URL=redis://my-redis-host:6379
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

---

## API Reference

### POST `/reward/decide`

**Request:**
```json
{
  "txn_id": "T1",
  "user_id": "U1",
  "merchant_id": "M1",
  "amount": 500.0,
  "txn_type": "purchase",
  "ts": "2024-01-01T10:00:00Z"
}
```

**Response:**
```json
{
  "decision_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "policy_version": "v1.0",
  "reward_type": "XP",
  "reward_value": 200,
  "xp": 200,
  "reason_codes": ["POWER_MULTIPLIER"],
  "meta": {
    "persona": "POWER",
    "multiplier": 2.0,
    "cooldown_active": false,
    "cache_backend": "memory"
  }
}
```

### GET `/health`

Returns service status, policy version, and active cache backend.

---

## Running Tests

```bash
cd reward-service
pytest tests/ -v
```

To run with coverage:
```bash
pip install pytest-cov
pytest tests/ -v --cov=app --cov-report=term-missing
```

Expected output: **all 31 tests pass** with no Redis dependency (uses in-memory store).

---

## Running the Load Test

### Prerequisites

```bash
pip install locust
```

### Headless mode (CI / terminal)

```bash
cd reward-service

# Ensure the service is running first
uvicorn app.main:app --host 0.0.0.0 --port 8000

# In a second terminal:
locust -f load_test/locustfile.py \
       --headless \
       --users 50 \
       --spawn-rate 10 \
       --run-time 60s \
       --host http://localhost:8000
```

### Interactive web UI

```bash
locust -f load_test/locustfile.py --host http://localhost:8000
# Open http://localhost:8089 in your browser
```

---

## Performance Results

### Test Environment
- OS: Windows 10
- Python: 3.12.1
- Workers: 1 (single uvicorn process)
- Cache: In-memory (no Redis)
- Load generator: Same machine as server
- Users: 50 concurrent

### Actual Results

```
============================================================
  LOAD TEST SUMMARY
============================================================
  Total requests   : 13,124
  Failures         : 0
  Avg latency (ms) : 211
  Median (ms)      : 200
  p95 latency (ms) : 310
  p99 latency (ms) : 410
  Max latency (ms) : 2281
  RPS              : ~220
============================================================
```

| Endpoint | p50 | p95 | p99 | RPS |
|---|---|---|---|---|
| POST /reward/decide | 200ms | 320ms | 420ms | ~160 |
| POST /reward/decide [idem] | 200ms | 330ms | 430ms | ~40 |
| GET /health | 140ms | 230ms | 300ms | ~20 |

### Why 300 RPS Was Not Met Locally

The 300 RPS target was not achieved in the local Windows environment due to the following bottlenecks:

1. **Windows process model** — `uvicorn --workers 4` on Windows uses `spawn` instead of `fork`. Each worker process starts from scratch with no shared memory, causing significant overhead compared to Linux.

2. **No Redis** — all cache reads and writes go through Python's in-memory dict protected by the GIL. Redis would handle this much faster and enable shared state across multiple workers.

3. **Load generator on same machine** — Locust and the server compete for the same CPU cores and RAM, artificially reducing both server throughput and load generation capacity.

4. **Single worker** — a single uvicorn process can only use one CPU core effectively due to Python's GIL.

### How 300+ RPS Would Be Achieved in Production

| Change | Expected Improvement |
|---|---|
| Linux + 4 uvicorn workers | 3-4x throughput (Linux uses `fork`) |
| Redis cache | Faster cache ops, shared state across workers |
| Separate load generator machine | Removes resource contention |
| Connection pooling | Reduces per-request overhead |

**Expected production result: 300–500 RPS on Linux + Redis + 4 workers + separate load generator.**

---

## Configuration

Edit `app/config/policy.yaml` and restart the service. Config is loaded **once at startup**.

| Key | Default | Description |
|-----|---------|-------------|
| `xp_per_rupee` | `0.2` | Base XP earned per ₹1 spent |
| `max_xp_per_txn` | `500` | Cap on XP per single transaction |
| `persona_multipliers.NEW` | `1.5` | XP multiplier for new users |
| `persona_multipliers.RETURNING` | `1.0` | XP multiplier for returning users |
| `persona_multipliers.POWER` | `2.0` | XP multiplier for power users |
| `daily_cac_cap.NEW` | `200.0` | Max ₹ monetary reward/day for NEW users |
| `daily_cac_cap.RETURNING` | `150.0` | Max ₹ monetary reward/day for RETURNING |
| `daily_cac_cap.POWER` | `300.0` | Max ₹ monetary reward/day for POWER |
| `prefer_xp_mode` | `false` | Force all rewards to XP type |
| `reward_type_weights` | `XP:0.6, CHECKOUT:0.3, GOLD:0.1` | Weights for reward type selection |
| `cooldown_seconds` | `60` | Min seconds between rewards per user |
| `idempotency_ttl_seconds` | `86400` | Cache TTL for idempotency records |

---

## Reason Codes

| Code | Meaning |
|------|---------|
| `IDEMPOTENT_RESPONSE` | Response served from idempotency cache |
| `POWER_MULTIPLIER` | User is a POWER persona (2× XP multiplier) |
| `NEW_USER_BONUS` | User is a NEW persona (1.5× XP multiplier) |
| `CAC_CAP_EXCEEDED` | Daily monetary reward cap exceeded; forced to XP |
| `XP_MODE_PREFERRED` | `prefer_xp_mode=true` in policy |
| `COOLDOWN_ACTIVE` | User rewarded within cooldown window |

---

## Cache Keys

| Pattern | Purpose |
|---------|---------|
| `idem:{txn_id}:{user_id}:{merchant_id}` | Idempotency store |
| `persona:{user_id}` | Cached persona |
| `last_reward:{user_id}` | Cooldown tracking |
| `cac:{user_id}:{YYYY-MM-DD}` | Daily CAC spend |

---

## Key Assumptions

1. **Determinism over randomness**: Reward type selection uses a hash of `user_id` mapped into weight buckets. Same user always gets the same reward type distribution, ensuring auditability.

2. **Monetary `reward_value`**: For non-XP rewards, `reward_value` is set to the transaction `amount` (integer-truncated). A real system would apply a conversion rate from policy.

3. **Personas are static**: `personas.json` is treated as a lookup table loaded at startup. In production, this would be a database/feature store call, but persona values are cached in Redis/memory to avoid repeated lookups.

4. **CAC cap is per calendar UTC day**: The `cac:{user_id}:{date}` key resets automatically when the date rolls over (TTL = 26 h). Timezone is UTC.

5. **Cooldown is advisory**: The cooldown flag appears as a `reason_codes` entry (`COOLDOWN_ACTIVE`) but does **not** block the reward. It is informational for downstream systems. In production, this could be made blocking via policy flag.

6. **Redis failure is non-fatal**: The service degrades gracefully to in-memory cache. This means idempotency/CAC state is process-local only (not shared across instances) when Redis is down — acceptable for single-instance deployments or as a short-term fallback.

7. **`reward_type_weights` must sum to ≥ 0**: The engine normalises weights, so they don't need to sum to exactly 1.0 in the YAML.

8. **No authentication**: The endpoint is unauthenticated. Production deployment should sit behind an API gateway / mTLS layer.