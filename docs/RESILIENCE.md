# MeetScribe resilience — TRACEN Vibe Coding Trail

How the 20 TRACEN topics map onto this project. The single source of the
patterns is `backend/app/resilience.py`; the routers, services and the
worker use it. Tunables live in `backend/app/config.py` (the `settings`
fields under "TRACEN resilience tunables").

## Applied

| Topic | Where | What it does |
|---|---|---|
| 1 Rate limiting | `app/main.py` (slowapi `Limiter`, 429 handler with `Retry-After`), `app/resilience.py:rate_limit_key` | Buckets per authenticated user id when a Bearer token is present, otherwise per IP. Limits: login 30/min, upload 60/min, process 30/min, chat 60/min (see `config.py`). |
| 2 Caching with TTL | `app/resilience.py:Cache` (Redis when reachable, bounded in-memory fallback), `app/routers/transcript.py`, `app/routers/ai.py` | Transcripts and summaries are cached for 300 s (configurable). Any write to a meeting invalidates all its cached reads (`invalidate_meeting_cache`). |
| 6 CI/CD | `.github/workflows/ci.yml` | Backend pytest + frontend build + Docker build check on every push/PR to main. No deploy target yet — deployment is manual. |
| 7 Docker | `backend/Dockerfile`, `frontend/Dockerfile`, `docker-compose.yml` | Backend, worker, frontend, Postgres and Redis all containerised. |
| 10/11 Circuit breaker + timeouts | `app/resilience.py:CircuitBreaker`, `app/services/summary_provider.py` | Ollama calls have strict connect/read timeouts and sit behind a breaker (5 failures → open 60 s, half-open trial). When open, the local heuristic summary is the graceful degradation. Frontend `src/lib/api.ts` aborts every request on a timeout. |
| 12/13 Retries + exponential backoff + jitter | `app/resilience.py:retry_sync`, `app/services/jobs.py`, `app/worker.py`, `frontend/src/lib/api.ts` | Backend retries only transient failures (timeouts / transport errors / 5xx), max 3 attempts, never 4xx. The frontend retries GETs and idempotent writes on 429/5xx, honouring `Retry-After`. |
| 14 Idempotency | `app/resilience.py` (DB-backed `IdempotencyKey`), `app/models.py`, `alembic/versions/0002_resilience.py`, routers `meetings.py`, `transcript.py`, `ai.py` | A retried create / upload / import / process / summary-generate with the same `Idempotency-Key` returns the original response instead of creating a duplicate. Same key + different body → 409 conflict. Keys expire after 24 h. |
| 15 Queues + dead-letter queue | `app/services/jobs.py`, `app/worker.py`, `app/models.py` (`Job.attempts/max_attempts/next_retry_at`) | Jobs record attempts. A failure schedules the next retry with backoff + jitter; after `max_attempts` (3) the job moves to status `dead_letter` instead of retrying forever. Celery/Redis is used when `CELERY_ENABLED=true` and the broker answers; otherwise the sync path runs in-process and the attempt count is still honoured across `POST /process` calls. A failed summary never destroys the transcript — the meeting stays `transcribed` (degraded) and the summary can be regenerated. |
| 20 Cron jobs | `docker-compose.yml` worker + `app/worker.py` | Background processing runs in the worker service; there is no in-app cron. (The GitHub profile-card workflow is a separate repo concern.) |

## Static site (GitHub Pages)

`meetscribe-2.html` + `meetscribe-worker.js` apply the same ideas
client-side: transcript analysis runs in a Web Worker so the UI never
freezes, worker calls have timeouts and fall back to the inline functions
when workers are unavailable, and analysis results are cached in
`localStorage` with a TTL.

## Skipped on purpose

| Topic | Why it does not fit this project |
|---|---|
| 3/4 Load balancing / reverse proxy | Single small app behind one host; no multi-instance deployment. If it ever scales out, put Nginx / a cloud LB in front — the app is already stateless except for the DB/Redis. |
| 5 API gateway | One FastAPI service; no microservices to front. JWT validation happens once in the auth dependency. |
| 8/9 Kubernetes / service discovery | Overkill for a single service + worker. Docker Compose is the right weight here. |
| 16 Pub/sub, 17 Event-driven architecture | One producer (API) and one consumer (worker) — a queue is enough; a topic/event bus adds nothing. |
| 18 Distributed transactions, 19 Saga | All writes for one meeting go through a single Postgres database in one SQL transaction. No cross-database flows exist, so there is nothing to coordinate. |

## Tests

`backend/tests/test_resilience.py` covers: backoff shape and jitter,
retryable vs non-retryable errors, retry exhaustion, breaker open /
half-open / closed transitions, cache TTL + expiry + invalidation,
idempotency replay / conflict / expiry, and job failure → retry →
dead-letter transitions. `backend/tests/test_meetscribe.py` covers the
existing API behaviour end to end.
