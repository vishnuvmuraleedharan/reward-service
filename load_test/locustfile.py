"""
Locust load test for the Reward Decision Microservice.

Target: 300 req/s
Runs random transactions across 50 simulated users.

Usage:
  # Headless (CI-friendly):
  locust -f load_test/locustfile.py \
         --headless \
         --users 50 \
         --spawn-rate 10 \
         --run-time 60s \
         --host http://localhost:8000 \
         --html load_test/report.html

  # Interactive web UI:
  locust -f load_test/locustfile.py --host http://localhost:8000
"""

from __future__ import annotations

import itertools
import random
import string
import uuid
from datetime import datetime, timezone

from locust import HttpUser, between, events, task


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_USER_IDS = [f"U{i}" for i in range(1, 21)]
_MERCHANT_IDS = [f"M{i}" for i in range(1, 11)]
_TXN_TYPES = ["purchase", "refund", "transfer"]

_txn_counter = itertools.count(1)


def _random_payload() -> dict:
    return {
        "txn_id": f"LT-{next(_txn_counter)}-{uuid.uuid4().hex[:8]}",
        "user_id": random.choice(_USER_IDS),
        "merchant_id": random.choice(_MERCHANT_IDS),
        "amount": round(random.uniform(10.0, 5000.0), 2),
        "txn_type": random.choice(_TXN_TYPES),
        "ts": datetime.now(tz=timezone.utc).isoformat(),
    }


def _idempotent_payload() -> dict:
    """Returns a payload that will be repeated (same txn_id) to test cache hit."""
    return {
        "txn_id": f"IDEM-{random.randint(1, 20)}",  # intentionally small range
        "user_id": random.choice(_USER_IDS[:5]),
        "merchant_id": "M1",
        "amount": 100.0,
        "txn_type": "purchase",
        "ts": datetime.now(tz=timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# Locust user
# ---------------------------------------------------------------------------

class RewardUser(HttpUser):
    """
    Simulates a client posting transactions to /reward/decide.

    80% unique transactions, 20% idempotent (cache-hit) requests.
    """

    wait_time = between(0.001, 0.01)  # tight wait to sustain 300 RPS across users

    @task(8)
    def post_unique_transaction(self) -> None:
        payload = _random_payload()
        with self.client.post(
            "/reward/decide",
            json=payload,
            catch_response=True,
        ) as resp:
            if resp.status_code == 200:
                resp.success()
            else:
                resp.failure(f"Unexpected status {resp.status_code}: {resp.text[:200]}")

    @task(2)
    def post_idempotent_transaction(self) -> None:
        payload = _idempotent_payload()
        with self.client.post(
            "/reward/decide",
            json=payload,
            name="/reward/decide [idem]",
            catch_response=True,
        ) as resp:
            if resp.status_code == 200:
                resp.success()
            else:
                resp.failure(f"Unexpected status {resp.status_code}: {resp.text[:200]}")

    @task(1)
    def health_check(self) -> None:
        with self.client.get("/health", name="/health", catch_response=True) as resp:
            if resp.status_code == 200:
                resp.success()
            else:
                resp.failure(f"Health check failed: {resp.status_code}")


# ---------------------------------------------------------------------------
# Event hooks — print p95 / p99 at end of test
# ---------------------------------------------------------------------------

@events.quitting.add_listener
def on_quitting(environment, **kwargs) -> None:  # type: ignore[no-untyped-def]
    stats = environment.runner.stats.total
    if stats.num_requests == 0:
        print("\n[load-test] No requests were made.")
        return

    print("\n" + "=" * 60)
    print("  LOAD TEST SUMMARY")
    print("=" * 60)
    print(f"  Total requests   : {stats.num_requests}")
    print(f"  Failures         : {stats.num_failures}")
    print(f"  Avg latency (ms) : {stats.avg_response_time:.1f}")
    print(f"  Median (ms)      : {stats.median_response_time:.1f}")
    print(f"  p95 latency (ms) : {stats.get_response_time_percentile(0.95):.1f}")
    print(f"  p99 latency (ms) : {stats.get_response_time_percentile(0.99):.1f}")
    print(f"  Max latency (ms) : {stats.max_response_time:.1f}")
    print(f"  RPS (current)    : {stats.current_rps:.1f}")
    print("=" * 60)

    if stats.num_failures > 0:
        failure_rate = stats.num_failures / stats.num_requests * 100
        print(f"Failure rate  : {failure_rate:.2f}%")
    else:
        print("No failures")
    print("=" * 60 + "\n")
