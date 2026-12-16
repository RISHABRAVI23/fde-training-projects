# Week 2 capstone design: the Notes platform

Builds on [Day 3's write-path design](../day-3/design.md) (isolation, locking, search, audit log).
This page is the whole-system view required before the capstone prompting.

**Status key:** BUILT = in `week-1/day-5/notes-api`. NOT PROVEN = written but not yet run for real.

## 1. Architecture

```mermaid
flowchart LR
    C[Client / e2e test / Locust] -->|HTTP locally, HTTPS with a domain| P["Caddy (reverse proxy)"]
    P -->|HTTP, adds X-Request-ID| A["Notes API (FastAPI + uvicorn)"]
    A -->|SQL| PG[("PostgreSQL 18<br/>also holds the job queue")]
    A -->|cache, rate limits, throttle| R[("Redis 7")]
    W["Worker"] -->|claims jobs, SKIP LOCKED| PG
    W -->|SMTP| M["Mail server<br/>(Mailpit locally)"]
    W -->|writes zip| E[("Export volume")]
    A -->|reads zip for download| E
```

| Part | Status | Where |
|---|---|---|
| Notes API, Postgres, Redis | BUILT | `notes_api/`, `compose.yaml` |
| Reverse proxy | BUILT | `deploy/Caddyfile`; the API publishes no port of its own |
| Job queue and worker | BUILT | `jobs.py`, `worker.py`; the `jobs` table |
| Email | BUILT | `mailer.py`; Mailpit in `compose.yaml` |
| Export | BUILT | `exports.py`, `routers/exports.py` |
| Container image and CI publish | BUILT, push NOT PROVEN until the Actions run is checked | `Dockerfile`, `ci.yml` |
| Deployment | NOT PROVEN: no server | `deploy/` (rehearsed on a laptop, including rollback) |

### Is a proxy implemented?
Yes, Caddy, in both compose files. The API believes `X-Forwarded-For` only from Caddy's fixed address
(`FORWARDED_ALLOW_IPS`).

## 2. Data flows

### 2a. Login (BUILT, except the proxy hop)
1. Client `POST /auth/login` with email + password (through the proxy once it exists).
2. API checks the throttle in **Redis** (5 failures per email / 20 per IP in 15 min).
   If Redis is unreachable the request gets **503** (it cannot safely allow anything).
3. API reads the user from **Postgres**, verifies the Argon2id hash.
4. Success: access token (JWT, 15 min) in the body, refresh token (14 days, rotated) in an
   `HttpOnly; Secure; SameSite=Strict; Path=/auth` cookie. The refresh token is stored hashed in Postgres.
5. Later requests: `Authorization: Bearer`, then a per-user token bucket in Redis, then the user lookup in Postgres.

### 2b. Share a note with notification (BUILT)
1. Owner `PUT /notes/{id}/shares/{username}`.
2. API, in **one** Postgres transaction: check ownership, insert the "send share email" job, write the
   `note_shares` row. A rolled-back share sends no email; a committed share is never lost.
3. The API answers without waiting for the email.
4. The worker claims the job, checks the share still exists, sends over SMTP, marks it done.
   Delivery is at-least-once: a worker dying between "sent" and "marked done" sends it twice.
   The idempotency key stops the same request being *queued* twice, not that.

### 2c. Export (BUILT)
My first guess (write it before reading on): _______________________________________________

What was built:
- `POST /exports` -> **202** with the export's id and a `Location` header. A second request while one is
  queued or running returns the same export.
- State: an `exports` row plus its job; the status is derived from the two, not stored twice.
- Crash halfway: the lease (5 min) expires, another attempt claims the job and writes to the same final
  file name. The zip is written to a temporary `.part` file and renamed, so there is never half a file.
  Checked by killing a worker mid-export: attempt 2 gave exactly one zip.
- Download: `GET /exports/{id}/download`, the owner only (404 for anyone else). 409 while not ready.

## 3. Failure table: what users see when something is down

"Today" is what the code does, read from the source; confirm it with the failure checks.
"Target" is what the table promises, and what the failure checks must prove.

| Down | Today (from the code) | Target |
|---|---|---|
| **Redis** | Reading a note: works, falls back to Postgres, warning logged (`cache.py`). Per-user rate limit: skipped, fail open (`rate_limit.py`). **Login and password-reset: 503** with `Retry-After: 5`, because the throttle cannot be checked. | Same as today. Decision to defend: login fails closed, reads fail open. |
| **Postgres** | Not handled specially: every request looks up the user in Postgres, so even cached notes fail. The driver error reaches `handle_unexpected_error` -> **503 + Retry-After: 5**, logged. `/health/ready` answers 503 and names `database`. (Seen with Postgres stopped.) | **503 + Retry-After**, not a 500, and a health check that reports it. Same as today. |
| **Worker** | _My prediction:_ sharing: the share is recorded in the outbox but no email goes out; it is sent as soon as the worker comes back and reads the queue. Export: the job stays queued, not done, until the worker comes back. | _Write it:_ what do users see when they share a note? When they request an export? |
| **Proxy** | The API publishes no port, so nothing outside can reach it. | Same: clients get connection refused. |

Hint for the worker row: the API only *enqueues*. Think about which requests still succeed, what
state a queued job sits in, and what the user sees when they ask for the export's status.

## 4. Open decisions
- Queue choice: decided, a Postgres table ([Day 5 comparison](../day-5/jobs-design.md)). Be ready to defend it.
- The worker shares the API's database user. Should it have its own with fewer rights?
- Export files are never deleted yet. How long should they live?

## 5. Why the proxy is not just decoration
- **TLS:** the refresh cookie is `Secure`, so it is only sent over HTTPS. Without a TLS-terminating
  proxy a deployed browser client cannot use refresh at all.
- **Client IP:** without care, `request.client.host` behind a proxy becomes the proxy's address for every
  user, so the 20-per-IP login limit would lock out everyone together. The fix is to trust the
  proxy's `X-Forwarded-For` **only** from the proxy's address (uvicorn `--forwarded-allow-ips`).
  Trusting it from anyone would let attackers dodge the limit by forging the header.
- **Request IDs:** the proxy stamps `X-Request-ID`; the API and worker log it, and jobs carry it, so one
  request can be followed across all three logs.

## 6. Capstone checklist (in the guide's order)
- [ ] Update this design document (facts updated; sections 2c and 3 still need my own answers)
- [x] End-to-end test through the proxy (`notes-api/e2e/`): register, login, create, share, email in Mailpit, export, download
- [x] Failure checks, run through Caddy on 2026-12-16 by stopping the worker, Redis, then Postgres:
  - Worker: share 204, friend could read at once, no email; export stayed `queued`, download 409. After the
    worker started again: one email, export `done`, download 200. The e2e test failed while it was down.
  - Redis: **first run failed**. Every request got an empty 503, because Caddy checked `/health/ready` and cut
    off the whole API. Caddy now checks `/health/live`; rerun: read 200, create 201, login 503.
  - Postgres: read, create and login 503; live 200; ready 503 naming `database`. All recovered by itself.
- [ ] Deploy through CI on merge to main
- [x] Load test with a p95 target set in advance, and a note on whether it was met
  - **First run: MISSED.** 1 API process: p95 460 ms (p50 200), 4662 requests, 39 req/s, 0 failures.
    Cause: the API container at about 115% CPU (one core) while Postgres used about 11%.
  - **After `WEB_CONCURRENCY=2`: met.** p95 100 ms and 92 ms in two runs (p50 about 52), about 59 req/s, 0 failures.
  - Conditions: through Caddy, everything on one laptop (load generator too), per-user rate limit raised for
    the test (`RATE_LIMIT_BURST`), so this says nothing about speed while users are being limited.
  - Target, set before running (suggested by Claude): p95 under 300 ms over all requests, 20 users,
    2 minutes, no failures
