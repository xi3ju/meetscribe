"""Resilience patterns for MeetScribe, from the TRACEN Vibe Coding Trail
(20 topics + Production Readiness checklist).

Implemented here, in one place, so every router/service uses the same rules:

- Topic 1  Rate limiting: per-IP / per-user buckets live in main.py + the
  routers (slowapi). The key function below prefers the authenticated user id.
- Topic 2  Caching with TTL: Cache (Redis when reachable, in-memory fallback).
  Only frequently-read, expensive data is cached (transcripts, summaries,
  action items). Every cached key has a TTL; writes invalidate the meeting.
- Topic 10/11 Circuit breaker + timeouts: CircuitBreaker wraps external
  services (Ollama). When open it fails fast and the caller degrades
  gracefully instead of hanging or cascading.
- Topic 12/13 Retries + exponential backoff + jitter: retry_sync retries
  only transient failures (timeouts / 5xx / transport errors), max 3
  attempts, never client errors (4xx).
- Topic 14 Idempotency: DB-backed Idempotency-Key store. A retried create /
  upload / import with the same key returns the original response instead
  of creating a duplicate.
- Topic 15 Queues + DLQ: jobs carry attempts/max_attempts/next_retry_at;
  exhausted jobs move to status "dead_letter" (the dead-letter queue).

Skipped on purpose (see docs/RESILIENCE.md): Kubernetes, sagas, two-phase
commit, pub/sub / event-driven architecture, API gateway, load balancer.
"""
import hashlib
import json
import logging
import random
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
from slowapi import Limiter
from slowapi.util import get_remote_address

logger = logging.getLogger("meetscribe.resilience")


def _now():
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------
# Backoff + retry (Topics 12/13)
# --------------------------------------------------------------------------
def backoff_delay(attempt: int, base: float = 1.0, cap: float = 30.0) -> float:
    """Exponential backoff with full jitter: 1s, 2s, 4s... + randomness so
    many clients don't retry at the exact same millisecond."""
    exp = min(cap, base * (2 ** max(0, attempt - 1)))
    return random.uniform(0, exp)


def is_retryable(exc: BaseException) -> bool:
    """Only transient failures are retried: timeouts, transport errors and
    5xx responses. Client errors (4xx) are never retried."""
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return 500 <= exc.response.status_code < 600
    return False


def retry_sync(fn, *, max_attempts: int = 3, base: float = 1.0, cap: float = 30.0,
               sleep=time.sleep, _name: str = "call"):
    """Call fn(); on a retryable failure wait backoff and try again, at most
    max_attempts times in total. Re-raises the last error when exhausted."""
    last_exc = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - retry decision is explicit
            last_exc = exc
            if not is_retryable(exc) or attempt >= max_attempts:
                raise
            delay = backoff_delay(attempt, base=base, cap=cap)
            logger.warning("%s failed (%s); retry %d/%d in %.1fs",
                           _name, exc, attempt, max_attempts, delay)
            sleep(delay)
    raise last_exc  # pragma: no cover - loop always raises or returns


# --------------------------------------------------------------------------
# Circuit breaker (Topics 10/11)
# --------------------------------------------------------------------------
class CircuitOpenError(RuntimeError):
    """Raised when the breaker is open: fail fast, don't call the service."""


class CircuitBreaker:
    """Closed -> (N consecutive failures) -> Open -> (reset timeout) ->
    Half-open (one trial call) -> Closed on success / Open on failure."""

    def __init__(self, name: str, failure_threshold: int = 5,
                 reset_timeout_seconds: float = 60.0):
        self.name = name
        self.failure_threshold = failure_threshold
        self.reset_timeout_seconds = reset_timeout_seconds
        self._lock = threading.Lock()
        self._state = "closed"
        self._failures = 0
        self._opened_at: float | None = None

    @property
    def state(self) -> str:
        with self._lock:
            if self._state == "open" and self._opened_at is not None:
                if time.monotonic() - self._opened_at >= self.reset_timeout_seconds:
                    self._state = "half-open"
            return self._state

    def call(self, fn, *args, **kwargs):
        state = self.state
        if state == "open":
            raise CircuitOpenError(
                f"Circuit breaker '{self.name}' is open; failing fast.")
        try:
            result = fn(*args, **kwargs)
        except Exception:
            with self._lock:
                self._failures += 1
                if self._failures >= self.failure_threshold:
                    self._state = "open"
                    self._opened_at = time.monotonic()
                    logger.warning("Circuit breaker '%s' opened after %d failures",
                                   self.name, self._failures)
            raise
        with self._lock:
            self._failures = 0
            self._state = "closed"
        return result

    def snapshot(self) -> dict:
        return {"state": self.state, "failures": self._failures,
                "threshold": self.failure_threshold}


_BREAKERS: dict[str, CircuitBreaker] = {}
_BREAKERS_LOCK = threading.Lock()


def get_breaker(name: str, failure_threshold: int = 5,
                reset_timeout_seconds: float = 60.0) -> CircuitBreaker:
    """One breaker per external service, shared across the process."""
    with _BREAKERS_LOCK:
        breaker = _BREAKERS.get(name)
        if breaker is None:
            breaker = CircuitBreaker(name, failure_threshold, reset_timeout_seconds)
            _BREAKERS[name] = breaker
        return breaker


def breaker_states() -> dict:
    return {name: b.snapshot() for name, b in _BREAKERS.items()}


def reset_breakers() -> None:
    """Tests only: clear all breaker state."""
    with _BREAKERS_LOCK:
        _BREAKERS.clear()


# --------------------------------------------------------------------------
# Cache with TTL (Topic 2)
# --------------------------------------------------------------------------
class MemoryTTLCache:
    """Thread-safe in-memory cache. Every entry has a TTL; entries expire
    automatically on read. Bounded so a runaway key set can't eat memory."""

    def __init__(self, max_entries: int = 1000):
        self._store: dict[str, tuple[dict, float]] = {}
        self._lock = threading.Lock()
        self.max_entries = max_entries

    def get(self, key: str):
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return None
            value, expires_at = entry
            if time.monotonic() > expires_at:
                del self._store[key]
                return None
            return value

    def set(self, key: str, value: dict, ttl_seconds: int):
        with self._lock:
            if len(self._store) >= self.max_entries:
                oldest = min(self._store, key=lambda k: self._store[k][1])
                del self._store[oldest]
            self._store[key] = (value, time.monotonic() + ttl_seconds)

    def delete(self, key: str):
        with self._lock:
            self._store.pop(key, None)

    def delete_prefix(self, prefix: str):
        with self._lock:
            for key in [k for k in self._store if k.startswith(prefix)]:
                del self._store[key]


class Cache:
    """Cache with TTL. Prefers Redis (shared across API + worker when it is
    reachable); falls back to the in-memory cache otherwise, so the app
    still works with no Redis running. Values must be JSON-serializable."""

    def __init__(self, redis_url: str | None = None, max_entries: int = 1000):
        self._redis_url = redis_url
        self._memory = MemoryTTLCache(max_entries=max_entries)
        self._redis = None
        self._redis_tried = False
        self.backend_name = "memory"

    def _redis_client(self):
        if self._redis_tried:
            return self._redis
        self._redis_tried = True
        if not self._redis_url:
            return None
        try:
            import redis as redis_lib
            client = redis_lib.Redis.from_url(
                self._redis_url, socket_connect_timeout=0.5, socket_timeout=1.0,
                decode_responses=True)
            client.ping()
            self._redis = client
            self.backend_name = "redis"
            logger.info("Cache backend: redis (%s)", self._redis_url)
        except Exception as exc:  # noqa: BLE001 - Redis is optional
            logger.warning("Redis unavailable (%s); using in-memory cache", exc)
            self._redis = None
        return self._redis

    def get(self, key: str):
        client = self._redis_client()
        if client is not None:
            try:
                raw = client.get(key)
                return json.loads(raw) if raw is not None else None
            except Exception as exc:  # noqa: BLE001 - fall through to memory
                logger.warning("Redis get failed (%s); using memory cache", exc)
                self._redis = None
                self.backend_name = "memory"
        return self._memory.get(key)

    def set(self, key: str, value: dict, ttl_seconds: int):
        client = self._redis_client()
        if client is not None:
            try:
                client.set(key, json.dumps(value), ex=ttl_seconds)
                return
            except Exception as exc:  # noqa: BLE001 - fall through to memory
                logger.warning("Redis set failed (%s); using memory cache", exc)
                self._redis = None
                self.backend_name = "memory"
        self._memory.set(key, value, ttl_seconds)

    def delete(self, key: str):
        client = self._redis_client()
        if client is not None:
            try:
                client.delete(key)
            except Exception:  # noqa: BLE001 - memory delete still runs
                pass
        self._memory.delete(key)

    def delete_prefix(self, prefix: str):
        client = self._redis_client()
        if client is not None:
            try:
                for key in client.scan_iter(match=prefix + "*"):
                    client.delete(key)
            except Exception:  # noqa: BLE001 - memory delete still runs
                pass
        self._memory.delete_prefix(prefix)


_cache: Cache | None = None


def get_cache() -> Cache:
    """Process-wide cache. Reads settings lazily so tests can reconfigure."""
    global _cache
    if _cache is None:
        from app.config import settings
        _cache = Cache(redis_url=settings.redis_url,
                       max_entries=settings.cache_max_entries)
    return _cache


def reset_cache() -> None:
    """Tests only: drop the process-wide cache (fresh backend detection)."""
    global _cache
    _cache = None


def meeting_cache_prefix(meeting_id: str) -> str:
    return f"meeting:{meeting_id}:"


def invalidate_meeting_cache(meeting_id: str) -> None:
    """Drop every cached read for a meeting after any write to it."""
    get_cache().delete_prefix(meeting_cache_prefix(meeting_id))


# --------------------------------------------------------------------------
# Idempotency (Topic 14)
# --------------------------------------------------------------------------
class IdempotencyConflict(RuntimeError):
    """Same Idempotency-Key reused with a different request body."""


def fingerprint_for(*parts) -> str:
    """Stable SHA-256 of the request's meaningful content."""
    canon = json.dumps([str(p) for p in parts], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def lookup_idempotency(db, owner_user_id: str, scope: str, key: str,
                       fingerprint: str, ttl_hours: int = 24):
    """Return (status_code, body) if this key already completed, None if it
    is new, or raise IdempotencyConflict if the key was used for a
    different request. Expired keys are treated as new."""
    from app.models import IdempotencyKey
    row = (db.query(IdempotencyKey)
           .filter(IdempotencyKey.owner_user_id == owner_user_id,
                   IdempotencyKey.scope == scope,
                   IdempotencyKey.key == key).first())
    if row is None:
        return None
    # SQLite returns naive datetimes; compare in naive UTC to avoid
    # offset-naive vs offset-aware TypeErrors.
    expires_at = row.expires_at
    if expires_at is not None:
        if expires_at.tzinfo is not None:
            expires_at = expires_at.replace(tzinfo=None)
        if expires_at <= datetime.now(timezone.utc).replace(tzinfo=None):
            db.delete(row)
            db.commit()
            return None
    if row.fingerprint != fingerprint:
        raise IdempotencyConflict(
            f"Idempotency-Key '{key}' was already used with a different request.")
    return row.response_status, json.loads(row.response_body_json or "{}")


def store_idempotency(db, owner_user_id: str, scope: str, key: str,
                      fingerprint: str, status_code: int, body: dict,
                      ttl_hours: int = 24):
    """Persist a completed response under the key. A lost race (same key
    stored concurrently) is ignored — the first stored response wins."""
    from app.models import IdempotencyKey
    from sqlalchemy.exc import IntegrityError
    row = IdempotencyKey(owner_user_id=owner_user_id, scope=scope, key=key,
                         fingerprint=fingerprint, response_status=status_code,
                         response_body_json=json.dumps(body),
                         expires_at=_now() + timedelta(hours=ttl_hours))
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()


def idempotency_key_of(request) -> str | None:
    """The client's Idempotency-Key header, if one was sent."""
    key = (request.headers.get("Idempotency-Key") or "").strip()
    return key or None


def check_idempotency(request, db, owner_user_id: str, scope: str,
                      fingerprint: str, ttl_hours: int = 24):
    """Replay check for an endpoint: returns (status, body) when this key
    already completed, None when the request is new. Raises
    IdempotencyConflict when the key was used for a different request."""
    key = idempotency_key_of(request)
    if not key:
        return None
    return lookup_idempotency(db, owner_user_id, scope, key, fingerprint, ttl_hours)


def save_idempotency(request, db, owner_user_id: str, scope: str,
                     fingerprint: str, status_code: int, body: dict,
                     ttl_hours: int = 24):
    """Persist a completed response under the client's key (no-op when no
    key was sent)."""
    key = idempotency_key_of(request)
    if key:
        store_idempotency(db, owner_user_id, scope, key, fingerprint,
                          status_code, body, ttl_hours)


# --------------------------------------------------------------------------
# Rate limiting (Topic 1)
# --------------------------------------------------------------------------
def rate_limit_key(request) -> str:
    """Bucket per authenticated user when a Bearer token is present,
    otherwise per IP. The token payload is only read for bucketing —
    authentication itself still happens in the auth dependency."""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        try:
            import base64
            payload_b64 = auth.split(" ", 1)[1].split(".")[1]
            payload_b64 += "=" * (-len(payload_b64) % 4)
            payload = json.loads(base64.urlsafe_b64decode(payload_b64))
            if payload.get("sub"):
                return f"user:{payload['sub']}"
        except Exception:  # noqa: BLE001 - fall through to IP bucket
            pass
    return f"ip:{get_remote_address(request)}"


limiter = Limiter(key_func=rate_limit_key)
