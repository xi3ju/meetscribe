"""Resilience tests — TRACEN Vibe Coding Trail rules as live behaviour.

Covers: rate limiting (429 + Retry-After), idempotency keys, caching with
TTL + invalidation, circuit breaker + graceful fallback, retries with
backoff (transient-only), and the dead-letter queue.
"""
import time
import uuid

import httpx
import pytest

from app.config import settings
from app.resilience import (CircuitBreaker, CircuitOpenError, backoff_delay,
                            get_breaker, get_cache, is_retryable, limiter,
                            reset_breakers, reset_cache, retry_sync)
from tests.test_meetscribe import TEXT, make_wav_bytes


@pytest.fixture()
def reset_limiter():
    limiter.reset()
    yield
    limiter.reset()


@pytest.fixture()
def fresh_resilience():
    reset_cache()
    reset_breakers()
    yield
    reset_cache()
    reset_breakers()


def _register(client, email):
    r = client.post("/api/v1/auth/register",
                    json={"email": email, "password": "password123"})
    assert r.status_code == 201, r.text
    return r.json()["access_token"]


# ---- Topic 1: rate limiting ----
def test_rate_limit_login_429_with_retry_after(client, reset_limiter, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_login", "3/minute")
    for i in range(3):
        r = client.post("/api/v1/auth/register",
                        json={"email": f"rl-{i}-{uuid.uuid4().hex[:6]}@example.com",
                              "password": "password123"})
        assert r.status_code == 201, r.text
    r = client.post("/api/v1/auth/register",
                    json={"email": f"rl-3-{uuid.uuid4().hex[:6]}@example.com",
                          "password": "password123"})
    assert r.status_code == 429, r.text
    assert r.headers.get("Retry-After"), "429 must carry a Retry-After header"
    assert r.json()["error"]["code"] == "RATE_LIMITED"
    assert r.json()["error"]["retry_after_seconds"] == 60


# ---- Topic 14: idempotency ----
def test_idempotency_create_meeting_no_duplicate(client, user_headers):
    headers = dict(user_headers, **{"Idempotency-Key": "meet-1"})
    body = {"title": "Idempotent retro", "language": "en"}
    r1 = client.post("/api/v1/meetings", headers=headers, json=body)
    assert r1.status_code == 201, r1.text
    mid = r1.json()["id"]
    r2 = client.post("/api/v1/meetings", headers=headers, json=body)
    assert r2.status_code == 201, r2.text
    assert r2.json()["id"] == mid, "replay must return the original meeting"
    mine = client.get("/api/v1/meetings", headers=user_headers).json()
    assert sum(1 for m in mine if m["title"] == "Idempotent retro") == 1
    # Same key, different body -> 422.
    r3 = client.post("/api/v1/meetings", headers=headers,
                     json={"title": "Different title", "language": "en"})
    assert r3.status_code == 422, r3.text


def test_idempotency_upload_no_duplicate(client, user_headers, meeting):
    headers = dict(user_headers, **{"Idempotency-Key": "up-1"})
    wav = make_wav_bytes()
    r1 = client.post(f"/api/v1/meetings/{meeting['id']}/recordings", headers=headers,
                     files={"file": ("test.wav", wav, "audio/wav")})
    assert r1.status_code == 201, r1.text
    rec_id = r1.json()["recording_id"]
    r2 = client.post(f"/api/v1/meetings/{meeting['id']}/recordings", headers=headers,
                     files={"file": ("test.wav", wav, "audio/wav")})
    assert r2.status_code == 201, r2.text
    assert r2.json()["recording_id"] == rec_id
    recs = client.get(f"/api/v1/meetings/{meeting['id']}/recordings",
                      headers=user_headers).json()
    assert len(recs) == 1


# ---- Topic 2: caching with TTL + invalidation ----
def test_transcript_cache_and_invalidation(client, user_headers, meeting, fresh_resilience):
    client.post(f"/api/v1/meetings/{meeting['id']}/transcript/import",
                headers=user_headers, json={"text": TEXT})
    me = client.get("/api/v1/auth/me", headers=user_headers).json()
    key = f"meeting:{meeting['id']}:transcript:{me['id']}"
    assert get_cache().get(key) is None
    r1 = client.get(f"/api/v1/meetings/{meeting['id']}/transcript", headers=user_headers)
    assert r1.status_code == 200
    assert get_cache().get(key) is not None, "first read should populate the cache"
    r2 = client.get(f"/api/v1/meetings/{meeting['id']}/transcript", headers=user_headers)
    assert r2.status_code == 200 and r2.json() == r1.json()
    # A write invalidates: the next read must show the edit.
    seg = r1.json()["segments"][0]
    r = client.patch(f"/api/v1/meetings/{meeting['id']}/transcript/segments/{seg['id']}",
                     headers=user_headers, json={"text": "Edited for cache test."})
    assert r.status_code == 200
    assert get_cache().get(key) is None, "segment edit must invalidate the transcript cache"
    r3 = client.get(f"/api/v1/meetings/{meeting['id']}/transcript", headers=user_headers)
    assert "Edited for cache test." in r3.json()["full_text"]


def test_summary_cache_invalidated_by_regenerate(client, user_headers, meeting, fresh_resilience):
    client.post(f"/api/v1/meetings/{meeting['id']}/transcript/import",
                headers=user_headers, json={"text": TEXT})
    me = client.get("/api/v1/auth/me", headers=user_headers).json()
    key = f"meeting:{meeting['id']}:summary:{me['id']}"
    client.post(f"/api/v1/meetings/{meeting['id']}/summary/generate", headers=user_headers)
    assert client.get(f"/api/v1/meetings/{meeting['id']}/summary", headers=user_headers).status_code == 200
    assert get_cache().get(key) is not None
    client.post(f"/api/v1/meetings/{meeting['id']}/summary/generate", headers=user_headers)
    assert get_cache().get(key) is None, "regenerate must invalidate the summary cache"


# ---- Topics 10/11/12/13: breaker, retry, timeouts ----
def test_circuit_breaker_opens_and_recovers():
    breaker = CircuitBreaker("test-breaker", failure_threshold=2, reset_timeout_seconds=0.05)
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        raise RuntimeError("boom")

    for _ in range(2):
        with pytest.raises(RuntimeError):
            breaker.call(flaky)
    assert breaker.state == "open"
    with pytest.raises(CircuitOpenError):
        breaker.call(flaky)
    assert calls["n"] == 2, "open breaker must not call the service"
    time.sleep(0.06)
    assert breaker.state == "half-open"
    assert breaker.call(lambda: "ok") == "ok"
    assert breaker.state == "closed"


def test_retry_only_transient_failures():
    calls = {"n": 0}

    def flaky_transient():
        calls["n"] += 1
        if calls["n"] < 3:
            raise httpx.ConnectError("down", request=httpx.Request("POST", "http://x"))
        return "done"

    assert retry_sync(flaky_transient, max_attempts=3, base=0.001, sleep=lambda _: None) == "done"
    assert calls["n"] == 3

    # A 4xx is never retried.
    def bad_request():
        req = httpx.Request("POST", "http://x")
        raise httpx.HTTPStatusError("bad", request=req, response=httpx.Response(400, request=req))

    calls["n"] = 0
    with pytest.raises(httpx.HTTPStatusError):
        retry_sync(lambda: (calls.__setitem__("n", calls["n"] + 1), bad_request())[1],
                   max_attempts=3, base=0.001, sleep=lambda _: None)
    assert calls["n"] == 1


def test_backoff_grows_with_jitter():
    delays = [backoff_delay(a, base=1.0, cap=30.0) for a in (1, 2, 3, 4)]
    assert 0 <= delays[0] <= 1
    assert 0 <= delays[1] <= 2
    assert 0 <= delays[2] <= 4
    assert 0 <= delays[3] <= 8
    assert backoff_delay(10, base=1.0, cap=30.0) <= 30.0


def test_ollama_failure_falls_back_to_heuristic(client, monkeypatch, fresh_resilience):
    """Ollama down -> breaker + retry -> local heuristic summary, never a crash."""
    from app.services import summary_provider
    monkeypatch.setattr(settings, "summary_provider", "ollama")
    monkeypatch.setattr(settings, "ollama_max_retries", 2)

    def boom(*args, **kwargs):
        raise httpx.ConnectError("ollama down", request=httpx.Request("POST", "http://x"))

    monkeypatch.setattr(httpx, "post", boom)
    data = summary_provider.summarize("m1", [], "We decided to launch on Friday. Priya will handle it.")
    assert data["provider"] == "local-heuristic"
    assert data["overview"]


def test_health_reports_cache_and_breakers(client, fresh_resilience):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["cache_backend"] in ("memory", "redis")
    assert "circuit_breakers" in r.json()


# ---- Topic 15: retries + dead-letter queue ----
def test_job_goes_to_dead_letter_after_max_attempts(client, user_headers, meeting, monkeypatch):
    monkeypatch.setattr(settings, "job_max_attempts", 2)
    wav = make_wav_bytes()
    client.post(f"/api/v1/meetings/{meeting['id']}/recordings", headers=user_headers,
                files={"file": ("test.wav", wav, "audio/wav")})
    r = client.post(f"/api/v1/meetings/{meeting['id']}/process", headers=user_headers)
    assert r.status_code == 200 and r.json()["status"] == "failed", r.text
    job_id = r.json()["job_id"]
    r = client.post(f"/api/v1/meetings/{meeting['id']}/process", headers=user_headers)
    assert r.status_code == 200 and r.json()["status"] == "dead_letter", r.text
    assert r.json()["job_id"] == job_id, "retries must reuse the same job, not start a new one"
    dlq = client.get("/api/v1/jobs/dead-letter", headers=user_headers).json()
    assert any(j["id"] == job_id for j in dlq)
    assert dlq[0]["attempts"] == 2
    # Retry from the DLQ: fresh attempts, fails again (still no faster-whisper)
    # but lands back in "failed", not straight in the DLQ.
    r = client.post(f"/api/v1/jobs/{job_id}/retry", headers=user_headers)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "failed"
    job = client.get(f"/api/v1/jobs/{job_id}", headers=user_headers).json()
    assert job["attempts"] == 1 and job["status"] == "failed"
    assert job["next_retry_at"], "a retryable failure must record when to retry"


def test_summary_failure_keeps_transcript(client, user_headers, meeting, monkeypatch):
    """Graceful degradation: if summarization itself blows up, the meeting
    keeps its transcript (status 'transcribed') instead of failing."""
    from app.services import summary_provider
    client.post(f"/api/v1/meetings/{meeting['id']}/transcript/import",
                headers=user_headers, json={"text": TEXT})
    monkeypatch.setattr(summary_provider, "summarize",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("summarizer exploded")))
    r = client.post(f"/api/v1/meetings/{meeting['id']}/process", headers=user_headers)
    assert r.status_code == 200 and r.json()["status"] == "completed", r.text
    assert "summary_degraded" in (r.json()["error"] or "")
    tr = client.get(f"/api/v1/meetings/{meeting['id']}/transcript", headers=user_headers)
    assert tr.status_code == 200 and "dashboard" in tr.json()["full_text"]
    m = client.get(f"/api/v1/meetings/{meeting['id']}", headers=user_headers).json()
    assert m["status"] == "transcribed"
