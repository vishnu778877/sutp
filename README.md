# Freight Load Posting Automation (Gmail → AI → Truckstop)

Gmail is the input, an LLM (your choice of provider) extracts loads, a validation engine gates them, and valid loads are posted
to Truckstop automatically. Only exceptions reach the **Needs Human Review** queue; there is no per-load approval step.

```
Gmail sync ─► process_message ─► classify ─► extract ─► normalize ─► validate ─► READY_TO_POST ─► Truckstop POST
 (poll + Pub/Sub)   (worker)      (LLM)       (LLM)      (code)      (code)         │                  │
                                                                         NEEDS_HUMAN_REVIEW ◄── edit ─┘ (auto revalidate + post)
```

| Path | What |
|---|---|
| `backend/` | FastAPI API (`app.main`), worker (`app.worker`), Alembic migrations, tests |
| `frontend/` | Next.js 15 + Tailwind dashboard (proxies `/api/*` to the backend) |
| `docs/API_CONTRACT.md` | REST contract between them |

Backend modules (`backend/app/services`): `gmail/` (OAuth, API, sync, Pub/Sub verify), `documents.py` (PDF/XLSX/XLS/CSV/DOCX/HTML),
`ai.py` + `llm/` (classification + extraction, provider adapters), `normalization.py`, `validation.py`, `duplicates.py`,
`truckstop/` (`reference.py` official IDs, `mapping.py`, `client.py` real API, `mock.py` test-only), `orchestrator.py`
(posting, retries, reconciliation), `jobs.py` (Postgres job queue), `state_machine.py` (all status changes go through it).

## Quick start (development)

Requirements: Python 3.13, Node 20+, Docker.

```powershell
cp .env.example .env                       # fill in values (see below)
docker compose up -d db                    # Postgres on localhost:55433

cd backend
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
$env:PYTHONPATH="."
.\.venv\Scripts\python -m alembic upgrade head      # migrations
.\.venv\Scripts\python -m uvicorn app.main:app --port 8000      # API
.\.venv\Scripts\python -m app.worker                            # worker (separate terminal; run N replicas if you like)

cd ..\frontend
npm install
$env:BACKEND_URL="http://localhost:8000"; npm run dev            # http://localhost:3000
```

Everything in Docker: `docker compose up --build` (api, worker, db, frontend).
Open http://localhost:3000, create the first account (it becomes the organization owner), then follow the checklist below.

## Configuration checklist (in order)

1. **`MASTER_KEY`** – Fernet key encrypting every stored secret (Gmail/Truckstop tokens, LLM keys). Required when `ENVIRONMENT=production`. Losing it makes stored secrets unreadable.
2. **AI provider** – *Settings → AI Providers*. Add your OpenAI, Anthropic, Gemini or OpenAI-compatible key + model name, then *Test* and *Activate*. There is no built-in default; with none active, emails wait (retrying every 10 min) and you are notified.
3. **Mailbox connection (choose one per organization, in *Email Integration*)**
   - **IMAP + app password** (no Google Cloud project needed): turn on 2-Step Verification on the mailbox account, create an app password (Google Account → Security → App passwords), make sure IMAP is allowed (Workspace admins can block it), then enter the address and app password. Read-only (`EXAMINE` + `BODY.PEEK`; nothing is marked, moved or deleted), fixed host `imap.gmail.com:993` with TLS verification, password stored Fernet-encrypted and write-only. An app password is broader than the OAuth read-only scope, so revoke it in the Google account when it is no longer used. Folders are the labels you pick in *Email Integration*.
   - **Google sign-in (OAuth)**: see the next step. Connecting a new mailbox by either method disconnects the previous one.
3b. **Google OAuth / Gmail API** (only for the sign-in method). The OAuth client ID/secret/redirect can be entered in the UI (*Email Integration → Google OAuth client*; per organization, secret encrypted and write-only); the `GOOGLE_*` env vars remain as the fallback. Run `alembic upgrade head` once for the new table.
   1. Google Cloud console → create a project → enable **Gmail API**.
   2. *OAuth consent screen* (Internal for a Workspace, or External + test users). Add scope `https://www.googleapis.com/auth/gmail.readonly` (also `openid`, `email`). Only read access is requested; the mailbox is never modified.
   3. *Credentials → OAuth client ID → Web application*. Authorized redirect URI = `GOOGLE_REDIRECT_URI` (default `http://localhost:3000/api/gmail/oauth/callback`; in production use your public URL).
   4. Put the client id/secret in `.env`, restart the API, then *Email Integration → Connect Gmail*. Passwords are never requested.
   Note: while the consent screen is in "Testing", Google expires refresh tokens after 7 days; publish the app (or use Internal) for production.
4. **Gmail Pub/Sub push (optional)** – polling (default every 120 s, configurable ≥30 s) always runs. For near-real-time: create a topic, grant `gmail-api-push@system.gserviceaccount.com` the *Publisher* role, create a **push** subscription to `https://<api>/api/webhooks/gmail/pubsub` with OIDC authentication (service account + audience), set `GMAIL_PUBSUB_TOPIC`, `PUBSUB_PUSH_AUDIENCE`, `PUBSUB_PUSH_SERVICE_ACCOUNT`. The endpoint verifies Google's signed token; the worker renews the `watch` automatically.
5. **Truckstop** – *Truckstop Integration*: choose `integration` (api-int.truckstop.com, test) or `production`, enter the client id/secret issued by Truckstop and the API user's username/password (Resource Owner flow), then *Test*. Optional `post_as_user_id`. See "Truckstop notes" below.
6. **Automation Rules** – filters, trusted senders, required fields (default: pickup city/state/date, delivery city/state, equipment, weight), min confidence (0.7), retry limit, notifications, and the **global auto-posting kill switch** (loads then wait in READY_TO_POST and post when re-enabled).

## Truckstop notes — read before going live

Implemented from the official docs (developer.truckstop.com): token endpoint `POST /auth/token?scope=truckstop` (Basic client auth; password and refresh grants; ~20 min access token, refresh serialized under a row lock), create `POST /loadmanagement/v2/load` with the documented body names/casing (`postasuserID`, `Dimensional`, `LoadActionAttributes`, `LoadLabel`, …), get/update/delete/search/search-fields, refresh (`/load/refresh/integrator`), boost (`POST`/`PUT /load/boost`). Equipment types, equipment options and commodities use the official ID tables (`truckstop/reference.py`); free text is never sent where an ID is required.

**Not verifiable from the public docs, so configured in *Truckstop Integration → Mapping* and must be confirmed on your account before production:**
- *Required fields.* The docs list no required flags. The conservative default set above is enforced; the payload is also checked against a JSON Schema derived from the documented structure.
- `stop_type_ids` (docs only show `1` and `2`; assumed pickup=1, delivery=2), `load_action` (`"4"` / `"PostOnly"` from the example), `transportation_mode_id` (1 = TL), `dimension_unit` (units not stated; feet assumed), commodity: if the email gives none, `default_commodity_id` is used when you configure one, otherwise the load goes to review.
- The token form field is documented as `grant_Type` (capital T) and is sent exactly so; if your tenant expects `grant_type`, change `grant_param_name`.
- Delete `reason` codes are undocumented in the public pages; the UI sends a text reason.
- Search field names are discovered at runtime via `/load/searchfield`; if no `LoadNumber` field exists the most recent pages are scanned and matched on `loadNumber` (our internal id, `LD-000123`).

**Duplicate-post safety.** One DB-unique posted record per load, a row lock + status check before every send, and each attempt is recorded. A timeout / 500 / 502 / 504 is *uncertain*: the load goes to `RETRY_PENDING`, and before any retry the system searches Truckstop for the load number; if found it is recorded as posted (never re-posted). 429 / 503 / connection-refused are known-not-processed and retried with backoff (1, 5, 15, 30, 60 min, up to `max_post_retries`). 400-class rejections → `POSTING_FAILED` (not retried). Auth failures → retry + notification.

## AI behaviour and safety
- The model has no tools; email/attachment text is passed as delimited untrusted data and output is JSON only, schema-validated (one automatic repair retry).
- Every extracted value must cite a source document and a verbatim `evidence` quote that is actually found in that document, otherwise the value is dropped (so it is treated as missing, never invented).
- Conflicts between sources (email vs attachment) are never auto-resolved; the load goes to review with all candidates shown (click one to apply).
- Updates/cancellations/rate-confirmations are classified and surfaced (activity + notification) but never silently change a Truckstop posting.
- Scanned PDFs without a text layer need OCR (`pip install pytesseract pdf2image` + Tesseract/Poppler); otherwise the attachment is flagged and the load reviewed.

## Security
Encrypted tokens/secrets at rest (Fernet), write-only credential APIs, bcrypt passwords, revocable JWT sessions, RBAC (owner/admin/member/viewer), org-scoped queries on every table, signed OAuth state, signed Pub/Sub verification, login rate limiting + API rate limit (in-memory; put a gateway limiter in front for multi-replica), private attachment storage (local dir or S3 with SSE) served only through an authenticated endpoint, no email bodies in logs, generic 500 responses.

## Tests
```powershell
docker exec automate-db-1 psql -U automate -c "create database automate_test"   # once
cd backend; $env:PYTHONPATH="."
.\.venv\Scripts\python -m pytest tests -q
```
57 tests: end-to-end scenarios A–D, reconciliation after timeouts, concurrent posting, validation/duplicate/conflict cases, Gmail sync/revocation, Truckstop client error classification (HTTP mocked), LLM provider adapters (HTTP mocked), document parsing, API/RBAC/tenant isolation. They use a **mock** Truckstop adapter and fake LLM; no real load is ever created. The mock adapter is also selectable as the `mock` environment only when `ALLOW_MOCK_INTEGRATIONS=true`.

## Deployment
Build images with `docker compose build`. Production: `ENVIRONMENT=production`, strong `MASTER_KEY`/`JWT_SECRET`, `ALLOW_SIGNUP=false` after bootstrap, managed Postgres, `STORAGE_BACKEND=s3`, TLS in front of API/frontend, run ≥1 worker replica (jobs use `FOR UPDATE SKIP LOCKED`, so replicas are safe), `alembic upgrade head` on each release (the compose `api` command does this). The frontend rewrite target `BACKEND_URL` is baked at build time (build arg in `frontend/Dockerfile`).

## Status / honesty
Verified here: 57 automated tests pass on Python 3.13 + PostgreSQL 16; the API and dashboard were started and every read endpoint returned 200 through the Next.js proxy; `tsc` and `next build` pass. **Not verified (needs your credentials):** a live Gmail OAuth round-trip, a live Truckstop token/post, and real LLM calls (adapters are tested against mocked HTTP only). Treat those integrations as untested until you run them against the Truckstop `integration` environment.
