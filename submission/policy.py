"""Gateway reliability policy — THIS is the file you edit (Parts B and C).

The frozen gateway (vlab/gateway.py) imports this module and calls the hooks
below on every request. The starter version runs, but it is naive on purpose:
no retry, no circuit breaker, no per-tenant limit, no load shedding. Measure
it first (`make baseline`, `make chaos`), then improve one hook at a time and
measure again. Keep every change you can justify with a number.

Rules: standard library only; do not import from vlab/; keep hook signatures.
"""

from __future__ import annotations

import random
import threading
import time

# --------------------------------------------------------------------------
# Tunables. The lab reads these; justify each value in REPORT.md.
# --------------------------------------------------------------------------
CONFIG = {
    "primary_model": "main-large",
    "fallback_model": "fallback-small",
    "max_attempts": 2,
    "request_timeout_s": 10.0,
    "max_inflight": 12,
    "tenant_rate_per_s": 10.0,
    "tenant_burst": 12,
    "breaker_failure_threshold": 3,
    "breaker_reset_s": 2.0,
}

_RETRYABLE_STATUSES = {429, 500, 502, 503, 504}
_BASE_BACKOFF_S = 0.04
_MAX_BACKOFF_CAP_S = 0.25
_SHED_TTFT_P95_MS = 650.0


# --------------------------------------------------------------------------
# B1 · Retry with backoff
# --------------------------------------------------------------------------
def backoff_delay(
    attempt: int, retry_after_s: float | None, rng: random.Random
) -> float:
    step = max(1, int(attempt))
    exp_cap = min(_MAX_BACKOFF_CAP_S, _BASE_BACKOFF_S * (2 ** (step - 1)))
    delay = rng.uniform(0.0, exp_cap)
    if retry_after_s is not None and retry_after_s > 0.0:
        delay = min(_MAX_BACKOFF_CAP_S, max(delay, float(retry_after_s)))
    return max(0.0, delay)


def is_retryable(status: int) -> bool:
    return int(status) in _RETRYABLE_STATUSES


# --------------------------------------------------------------------------
# B2 · Circuit breaker (one instance per model)
# --------------------------------------------------------------------------
class CircuitBreaker:
    """TODO: closed -> open after N consecutive failures -> half-open after
    `reset_s` (let one probe through) -> closed on success / open on failure.
    The starter never opens, so every request keeps hammering a dead model."""

    def __init__(self, failure_threshold: int, reset_s: float):
        self.failure_threshold = max(1, int(failure_threshold))
        self.reset_s = max(0.0, float(reset_s))
        self.state = "closed"
        self._lock = threading.Lock()
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._probe_in_flight = False

    def allow(self) -> bool:
        with self._lock:
            current = now()
            if self.state == "closed":
                return True

            if self.state == "open":
                if (
                    self._opened_at is not None
                    and (current - self._opened_at) >= self.reset_s
                ):
                    self.state = "half-open"
                    self._probe_in_flight = True
                    return True
                return False

            if self.state == "half-open":
                if not self._probe_in_flight:
                    self._probe_in_flight = True
                    return True
                return False

            return False

    def record(self, success: bool) -> None:
        with self._lock:
            current = now()
            self._probe_in_flight = False

            if success:
                self.state = "closed"
                self._consecutive_failures = 0
                self._opened_at = None
                return

            if self.state == "half-open":
                self.state = "open"
                self._opened_at = current
                return

            self._consecutive_failures += 1
            if self._consecutive_failures >= self.failure_threshold:
                self.state = "open"
                self._opened_at = current


# --------------------------------------------------------------------------
# C1 · Per-tenant token bucket
# --------------------------------------------------------------------------
class TokenBucket:
    """Requests-per-second limit for one tenant. The starter allows everything.
    TODO: refill `rate_per_s` tokens per second up to `burst`; take one per
    request; must be thread-safe (the gateway is multi-threaded)."""

    def __init__(self, rate_per_s: float, burst: int):
        self.rate_per_s = max(0.0, float(rate_per_s))
        self.burst = max(1, int(burst))
        self.lock = threading.Lock()
        self._tokens = float(self.burst)
        self._last_refill = now()

    def allow(self) -> bool:
        with self.lock:
            current = now()
            elapsed = max(0.0, current - self._last_refill)
            self._last_refill = current

            if self.rate_per_s > 0.0 and elapsed > 0.0:
                self._tokens = min(
                    float(self.burst), self._tokens + elapsed * self.rate_per_s
                )

            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return True
            return False


# --------------------------------------------------------------------------
# C2 · Admission control / load shedding
# --------------------------------------------------------------------------
def should_shed(inflight: int, recent_p95_ttft_ms: float | None) -> bool:
    """Called before a request is admitted. Return True to answer 503 now
    (fast failure) instead of queueing a request that will miss the SLO anyway.
    `inflight` = requests currently inside the gateway; `recent_p95_ttft_ms` =
    p95 TTFT of the last ~50 completed requests (None until enough data).
    TODO: shed on CONFIG["max_inflight"] and/or on latency."""
    max_inflight = int(CONFIG.get("max_inflight", 12))
    if inflight >= max_inflight:
        return True
    if recent_p95_ttft_ms is not None and recent_p95_ttft_ms >= _SHED_TTFT_P95_MS:
        return True
    return False


def now() -> float:
    return time.monotonic()
