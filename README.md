<div align="center">

<img src="assets/banner.png" width="100%" alt="MeetScribe Ã¢ÂÂ AI Meeting Assistant"/>

[![Live Website](https://img.shields.io/badge/Live_Website-Try_it_now-2563EB?style=for-the-badge)](https://xi3ju.github.io/meetscribe/)
![Python](https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white)
![Next.js](https://img.shields.io/badge/Next.js-000000?style=for-the-badge&logo=nextdotjs&logoColor=white)

**Multilingual meeting assistant: audio upload + live browser recording, transcription, optional speaker diarization, grounded AI summaries, action items, meeting search, grounded Q&A, and TXT / JSON / PDF exports. Premium black + crimson theme.**

</div>

---

## Ã°ÂÂÂ Live website

Open https://xi3ju.github.io/meetscribe/ Ã¢ÂÂ record in the browser, upload audio, or paste a transcript. No account needed for the live demo.

## Requirements

- Python 3.12
- Node.js 20+, npm
- Docker Desktop (optional, only for the Docker quick start)
- PostgreSQL and Redis are started by Docker; SQLite works with zero setup for local dev

## Supported formats

- Audio upload: WAV, MP3, M4A and WebM, up to 100 MB, magic-byte checked
- Transcript import: plain text, or a `.txt` transcript file
- Exports: TXT, JSON and PDF

## How to use it

1. Register and log in (or use the live demo, which needs no account).
2. Create a meeting, then upload audio, record in the browser, or import a transcript.
3. Run Process to transcribe, diarize and summarise it.
4. Read the summary and action items, and ask questions in Q&A — answers cite evidence.
5. Export the meeting as TXT, JSON or PDF.



## Ã°ÂÂÂ Quick start (Windows PowerShell)

```powershell
# Backend
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
uvicorn app.main:app --reload

# Frontend (another terminal)
cd frontend
npm install
Copy-Item .env.local.example .env.local
npm run dev
```

Open http://localhost:3000 ÃÂ· API http://localhost:8000 ÃÂ· API docs http://localhost:8000/docs

## Ã°ÂÂÂ³ Docker

```bash
docker compose up --build
```

Starts PostgreSQL, Redis, backend, Celery worker and frontend. The worker only
takes over jobs when `CELERY_ENABLED=true` (set in compose for the worker); the
API otherwise processes synchronously in-process.

---

## Ã°ÂÂÂ¡ API (base `/api/v1`)

| Method | Endpoint | Description |
|---|---|---|
| GET | `/health` | Health + provider config |
| GET | `/api/v1/providers` | Provider state (local vs cloud) |
| POST | `/api/v1/auth/register` | Register (bcrypt + JWT) |
| POST | `/api/v1/auth/login` | Login |
| GET | `/api/v1/auth/me` | Current user |
| GET/POST | `/api/v1/meetings` | List (q/status/language) / create |
| GET/PATCH/DELETE | `/api/v1/meetings/{id}` | Get / update / delete (removes audio + exports) |
| POST | `/api/v1/meetings/{id}/recordings` | Multipart audio upload (WAV/MP3/M4A/WebM, 100 MB, magic-byte checked) |
| GET | `/api/v1/meetings/{id}/recordings` | List recordings |
| GET | `/api/v1/meetings/{id}/recordings/{rid}/audio` | Authenticated audio stream (private storage) |
| POST | `/api/v1/meetings/{id}/process` | Transcribe Ã¢ÂÂ diarize Ã¢ÂÂ summarize (sync; Celery when enabled) |
| GET | `/api/v1/jobs/{job_id}` | Job status |
| POST | `/api/v1/meetings/{id}/transcript/import` | Import plain-text transcript (sentence segments) |
| POST | `/api/v1/meetings/{id}/transcript/import-file` | Import .txt transcript file |
| GET | `/api/v1/meetings/{id}/transcript` | Transcript + segments |
| PATCH | `/api/v1/meetings/{id}/transcript/segments/{sid}` | Edit a segment |
| PATCH | `/api/v1/meetings/{id}/speakers/{sid}` | Rename a speaker |
| POST | `/api/v1/meetings/{id}/summary/generate` | Generate grounded summary |
| GET | `/api/v1/meetings/{id}/summary` | Summary |
| GET | `/api/v1/meetings/{id}/action-items` | Action items |
| POST | `/api/v1/meetings/{id}/chat` | Grounded Q&A (says "insufficient evidence" when nothing matches) |
| POST | `/api/v1/meetings/{id}/exports` | Create export (txt/json/pdf) |
| GET | `/api/v1/exports/{id}` | Download export |

---

## Ã°ÂÂ§Â  How the AI works (honest labels)

- **Transcription:** `FasterWhisperAdapter` Ã¢ÂÂ uses faster-whisper when installed.
  It is **not** a dependency: without it, `/process` on audio fails with a clear
  error telling you to install it or import a transcript. No fake transcripts, ever.
- **Diarization:** heuristic only (neutral Speaker 1/2 by turn-taking / silence gaps),
  clearly labelled; rename speakers in the UI. Not a speaker-identification model.
- **Summary:** local heuristic by default (overview, key points, decisions, action
  items, unresolved questions, follow-up email draft), all with evidence segment ids.
  Owner/due-date are set **only** when explicitly stated, otherwise null.
  With `SUMMARY_PROVIDER=ollama` it calls Ollama over HTTP and validates the JSON
  with Pydantic, falling back to the heuristic (logged) on failure.
- **Q&A:** keyword retrieval over transcript segments; answers cite evidence and
  say "insufficient evidence" when nothing matches.
- **Cloud:** `CLOUD_AI_ENABLED=false` by default. There is no cloud provider
  adapter in this build and no silent cloud fallback.

## Ã¢ÂÂÃ¯Â¸Â Background jobs

`app/services/jobs.py::enqueue_job` tries Celery when `CELERY_ENABLED=true` and
the broker answers; otherwise it runs the synchronous path in-process. Job states:
`created Ã¢ÂÂ uploaded Ã¢ÂÂ queued Ã¢ÂÂ processing Ã¢ÂÂ transcribed Ã¢ÂÂ summarizing Ã¢ÂÂ completed`,
terminal `failed` / `cancelled`.

## Ã°ÂÂÂ§ Configuration

See `.env.example`. Key vars: `SECRET_KEY`, `DATABASE_URL` (SQLite default
`sqlite:///./meetscribe.db`, PostgreSQL via URL), `STORAGE_ROOT`, `MAX_UPLOAD_MB`
(default 100), `TRANSCRIPTION_PROVIDER`, `SUMMARY_PROVIDER` (`local`|`ollama`),
`OLLAMA_BASE_URL` / `OLLAMA_MODEL`, `CLOUD_AI_ENABLED`, `CORS_ORIGINS`.

## Ã°ÂÂÂÃ¯Â¸Â Migrations

Alembic is configured (`backend/alembic.ini`, `alembic/env.py`, initial revision
`alembic/versions/0001_initial.py`). The app also creates tables on startup for
dev convenience. Apply migrations with:

```bash
cd backend && alembic upgrade head
```

## Ã¢ÂÂ Tests

```bash
cd backend
pytest -q
```

29 tests: auth, ownership isolation, upload validation (bad format / bad magic bytes /
oversized), transcript import + segment editing, summary extraction (decisions,
owner/due only when stated, unresolved questions), grounded Q&A (evidence +
insufficient-evidence), exports (txt/json/pdf bytes), job status, speaker rename,
audio stream ownership, delete removes stored audio.

## Ã¢ÂÂ Ã¯Â¸Â What works / what doesn't (Part 1)

Works: everything above, verified by 29 pytest tests + a live curl run
(register Ã¢ÂÂ create Ã¢ÂÂ WAV upload Ã¢ÂÂ transcript import Ã¢ÂÂ summary Ã¢ÂÂ chat Ã¢ÂÂ exports
txt/json/pdf Ã¢ÂÂ process Ã¢ÂÂ providers).

Not implemented / not tested in Part 1:
- Real Whisper model download and live transcription (faster-whisper not installed
  in this environment; adapter raises a clear error instead).
- Real diarization model (heuristic only).
- Cloud speech / cloud LLM providers (none included; no silent fallback).
- Alembic migrations applied against a live PostgreSQL (config + initial revision
  exist; only SQLite was exercised).
- Chunked/streaming live transcription (MediaRecorder uploads the finished file).
- Workspaces / team sharing, DOCX export, WebSocket job events (polling instead).
- No end-to-end browser test of the frontend; `next build` was run (see report).

---

Live demo: https://xi3ju.github.io/meetscribe/

## Exports

MeetScribe can export a meeting's transcript, summary, and action items in three formats:

- **TXT** — plain-text export of the meeting.
- **JSON** — structured data export of the meeting.
- **PDF** — formatted document export of the meeting.

Exports are created via the exports endpoint.



## Troubleshooting a failed upload

If an upload fails, check these in order:

- **File format:** upload a WAV, MP3, M4A, or WebM file. Other formats are rejected.
- **File size:** keep the file at or below the 100 MB upload limit.
- **Corrupt or mislabelled file:** the backend checks the file's contents, not just its extension, so a file renamed to `.mp3` that is not really an MP3 will be rejected. Re-export it from the app that recorded it and try again.
- **Transcription not available:** if the job fails with an error about faster-whisper, the backend's transcription engine is not installed or not reachable. Install the backend dependencies and try the upload again.
- **Check the job status:** after uploading, the meeting's job status shows whether it is queued, processing, transcribed, summarizing, completed, or failed. If it shows `failed`, fix the cause above and upload again.


## Supported browsers

MeetScribe runs in the browser:

- **Using the live demo or a local frontend:** open it in a modern, up-to-date browser. The live demo is a static site, so there is nothing to install to view it.
- **Recording in the browser:** recording uses the browser's MediaRecorder, which uploads the finished file when you stop. Use a browser version that supports MediaRecorder if you want to record in the browser.
- **Uploading a file instead:** uploading an existing recording does not need recording support, so any modern browser that can open the site can upload a WAV, MP3, M4A, or WebM file.


## Project structure

- `frontend/` — the Next.js frontend. It is built to `frontend/out` and served as a static site.
- `backend/` — the FastAPI backend (`uvicorn app.main:app`). It uses SQLite by default and PostgreSQL when `DATABASE_URL` is set.
- `assets/` — screenshots and recordings used in this README.
- `docker-compose.yml` — runs the frontend, backend, PostgreSQL, Redis, and Celery worker together.
- `RunMeetscribe.ps1` — Windows PowerShell script that starts the app.
- `.env.example` — example environment variables for the backend (copy it to `.env`).
- `.github/` — GitHub Actions workflows that run the backend tests and the frontend build.


## Where your data lives

- **Database:** by default the backend uses SQLite (`meetscribe.db`). Set `DATABASE_URL` to use PostgreSQL instead.
- **Uploaded audio:** recordings are saved under `STORAGE_ROOT` (default `backend/storage`).
- **Deleting a meeting:** deleting a stream removes the stored audio file, along with its transcript, summary, action items, and Q&A rows.
- **Your meetings are yours:** each user only sees their own meetings, so one user's uploads are not visible to another user.


## Accounts and authentication

- **Signing in:** register from the frontend, then log in with your email and password.
- **Sessions:** the frontend stores the JWT in `localStorage` and sends it as a `Bearer` token in the `Authorization` header on API requests.
- **Passwords:** passwords are hashed with bcrypt.
- **Signing key:** set `SECRET_KEY` in the backend environment. If it is not set, a random key is generated at startup.
