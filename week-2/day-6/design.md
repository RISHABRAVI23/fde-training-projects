# Week 2 capstone design: the Notes platform

Builds on [Day 3's write-path design](../day-3/design.md) (isolation, locking, search, audit log).
This page is the whole-system view required before the capstone prompting.

**Status key:** BUILT = exists in `week-1/day-5/notes-api` and was read in the code today.
NOT BUILT = designed here, to be built with Claude in the capstone steps.

## 1. Architecture

```mermaid
flowchart LR
    C[Client / test / Locust] -->|HTTPS| P["Reverse proxy (Caddy)<br/>NOT BUILT"]
    P -->|HTTP, adds X-Request-ID| A["Notes API (FastAPI + uvicorn)<br/>BUILT, not containerised"]
    A -->|SQL| PG[("PostgreSQL 18<br/>BUILT")]
    A -->|cache, rate limits, throttle| R[("Redis 7<br/>BUILT")]
    A -->|enqueue export / email job| Q[["Job queue<br/>NOT BUILT"]]
    Q --> W["Worker<br/>NOT BUILT (toy asyncio worker only)"]
    W -->|SQL| PG
    W -->|SMTP| M["Mailpit<br/>NOT BUILT"]
    W -->|write file| E[("Export storage<br/>NOT BUILT")]
```

| Part | Status | Evidence |
|---|---|---|
| Notes API | BUILT | `week-1/day-5/notes-api/notes_api/` |
| PostgreSQL | BUILT | `week-1/day-5/compose.yaml`, port 15432 |
| Redis | BUILT | same compose file; cache, login throttle, per-user rate limit |
| Reverse proxy | NOT BUILT | no Caddy/nginx config anywhere; the API is hit directly on `:8000` |
| Worker | NOT BUILT | `week-2/day-5/worker.py` is a standalone asyncio retry/dead-letter exercise, not connected to the API, a queue or Postgres |
| Mailpit / real email | NOT BUILT | `mailer.py` only has `LogMailer`, which writes reset links to a log |
| Export feature | NOT BUILT | no export route, job or file storage exists |
| Dockerfile for the API | NOT BUILT | only the URL shortener has one |
| Deployment | NOT BUILT | `ci.yml` runs lint, types, tests and gitleaks; it never deploys |

### Is a proxy implemented?
No. The only trace is a comment in `notes_api/routers/auth.py` (the client-IP helper): it ignores
`X-Forwarded-For` on purpose and says "behind a real proxy, configure uvicorn's `--forwarded-allow-ips`".
That is a note to your future self, not a proxy. See section 5 for why this matters.

## 2. Data flows

### 2a. Login (BUILT, except the proxy hop)
1. Client `POST /auth/login` with email + password (through the proxy once it exists).
2. API checks the throttle in **Redis** (5 failures per email / 20 per IP in 15 min).
   If Redis is unreachable the request gets **503** (it cannot safely allow anything).
3. API reads the user from **Postgres**, verifies the Argon2id hash.
4. Success: access token (JWT, 15 min) in the body, refresh token (14 days, rotated) in an
   `HttpOnly; Secure; SameSite=Strict; Path=/auth` cookie. The refresh token is stored hashed in Postgres.
5. Later requests: `Authorization: Bearer`, then a per-user token bucket in Redis, then the user lookup in Postgres.

### 2b. Share a note with notification (sharing BUILT, notification NOT BUILT)
1. Owner `PUT /notes/{id}/shares/{username}`.
2. API, in one Postgres transaction: check the caller owns the note, write the `note_shares` row.
3. NOT BUILT: in the **same transaction**, insert a "send share email" job (an outbox row), so a
   rolled-back share sends no email and a committed share is never lost.
4. NOT BUILT: the worker picks up the job, sends via SMTP to Mailpit, marks it done.
   Delivery is at-least-once, so the job must be idempotent (a retry must not email twice).
5. The API's answer to the owner does not wait for the email.

### 2c. Export (NOT BUILT: all of it)
My first guess (write it before reading on): _______________________________________________

Questions the design must answer:
- Which route starts it, and what does it return immediately (202 + a job id?)
- Where does the job state live (Postgres row: queued / running / done / failed)?
- If the worker crashes halfway, what makes the user get **exactly one** export?
  (Hint from the guide: at-least-once delivery + an idempotency key on the job.)
- Where is the file stored, and how does the user download it (and who may)?

## 3. Failure table: what users see when something is down

"Today" is what the code does, read from the source; confirm it with the failure checks.
"Target" is what the table promises, and what the failure checks must prove.

| Down | Today (from the code) | Target |
|---|---|---|
| **Redis** | Reading a note: works, falls back to Postgres, warning logged (`cache.py`). Per-user rate limit: skipped, fail open (`rate_limit.py`). **Login and password-reset: 503** with `Retry-After: 5`, because the throttle cannot be checked. | Same as today. Decision to defend: login fails closed, reads fail open. |
| **Postgres** | Not handled specially: every request looks up the user in Postgres, so even cached notes fail. The driver error reaches `handle_unexpected_error` -> **500 internal_error**. | **503 + Retry-After**, not a 500, and a health check that reports it. (GAP: needs a handler for database connection errors.) |
| **Worker** | _My prediction:_ ____________________________________________ | _Write it:_ what do users see when they share a note? When they request an export? |
| **Proxy** | n/a: no proxy yet. | Clients get connection refused; the API itself is not reachable from outside, only through the proxy. |

Hint for the worker row: the API only *enqueues*. Think about which requests still succeed, what
state a queued job sits in, and what the user sees when they ask for the export's status.

## 4. Open decisions
- Queue choice: Postgres outbox table vs Redis list vs a real broker. Needs a decision record
  (the guide lists "queue choice" as something to defend on Monday).
- Does the worker share the API's database user, or get its own with fewer rights?
- How long do export files live, and what deletes them (the scheduled cleanup job)?

## 5. Why the proxy is not just decoration
- **TLS:** the refresh cookie is `Secure`, so it is only sent over HTTPS. Without a TLS-terminating
  proxy a deployed browser client cannot use refresh at all.
- **Client IP:** behind the proxy, `request.client.host` becomes the proxy's address for every
  user, so the 20-per-IP login limit would lock out everyone together. The fix is to trust the
  proxy's `X-Forwarded-For` **only** from the proxy's address (uvicorn `--forwarded-allow-ips`).
  Trusting it from anyone would let attackers dodge the limit by forging the header, which is
  why the code ignores it today.
- **Request IDs:** the proxy stamps `X-Request-ID`, the API and worker log it, and that is how one
  request is followed across all logs in Monday's demo. The API does not read or log it yet.

## 6. Capstone checklist (in the guide's order)
- [ ] Update this design document (this file; sections 2c and 3 need my own answers)
- [ ] End-to-end test through the proxy: register, login, create, share, email in Mailpit, export, download
- [ ] Failure checks: stop Redis, then the worker, and match the table
- [ ] Deploy through CI on merge to main
- [ ] Load test with a p95 target set in advance, and a note on whether it was met
