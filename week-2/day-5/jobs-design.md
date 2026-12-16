# Day 5 design: queue choice and job table

## 1. Queue choice

### The two options

**A. Postgres queue: a `jobs` table, workers claim rows with `SELECT ... FOR UPDATE SKIP LOCKED`.**
`SKIP LOCKED` means "skip rows another worker has already locked instead of waiting", so many workers
can pull different jobs at once without blocking each other. This is Wednesday's idea.

**B. A Redis-backed job library** (RQ, SAQ, Huey, arq, Celery, Dramatiq...). Jobs are Redis lists/streams
managed by the library, which also provides the worker loop, retries and scheduling.

### Comparison

| Criterion | A. Postgres `SKIP LOCKED` | B. Redis library |
|---|---|---|
| Delivery guarantee | At-least-once. A job is claimed inside a transaction; if the worker dies, the lock is released and another worker takes it. | At-least-once only if the library acknowledges after the work (visibility timeouts). Depends on the library. Redis persistence settings (RDB/AOF) decide whether queued jobs survive a Redis restart. |
| Atomic with the business write | **Yes.** The job row is inserted in the same transaction as the share/reset. A rolled-back share leaves no job. This is the transactional outbox for free. | **No.** Postgres commit and Redis enqueue are two systems: the dual-write problem. You still need an outbox table plus a relay that copies rows into Redis. |
| Retries / backoff | I write them: `attempts`, `run_after` columns, `run_after = now + backoff + jitter`. A small amount of code and fully visible. | Built in (varies by library). |
| Scheduling / delayed jobs | `run_after` column handles delayed jobs. A scheduled cleanup needs a trigger (cron or systemd timer inserting a job). | Often built in (cron-style scheduling in some libraries). |
| Monitoring | Plain SQL: `SELECT status, count(*) FROM jobs GROUP BY status`; dead jobs are rows with `status='dead'`. | Library dashboards if any; otherwise inspect Redis keys. |
| Throughput ceiling | Fine for hundreds of jobs/second. Polling adds latency (mitigated by `LISTEN/NOTIFY`). Not for huge volumes. | Higher throughput, lower latency. |
| Extra moving parts | None. Postgres is already running. | Redis is already running, but it is also our cache and rate limiter: a queue backlog or a `FLUSHDB` (which the README suggests for clearing throttles!) would hit the queue too. |
| Maintenance risk | None: it is Postgres plus ~100 lines of mine. | Depends on the library, see below. |

### Library maintenance (checked via web search; confirm on GitHub before relying on it)
- **arq:** its README and PyPI page say it is in **maintenance-only mode** (issue #510), though it still publishes releases. A poor fit for something new.
- **RQ, SAQ, Huey:** listed as active by third-party comparisons; RQ's PyPI page shows a 3.0.0 release in Oct 2026. These are aggregator pages with inconsistent dates, so treat it as "probably active", not proof.
- **Celery, Dramatiq:** I could not confirm current status from these results. Check their GitHub releases directly.

### Decision: **A, the Postgres `SKIP LOCKED` queue**
1. The most important requirement is "a rolled-back share never sends an email". With A that is
   automatic, because the job insert shares the transaction. With B it needs an outbox anyway, so B
   adds a second system without removing the hard part.
2. Our volume is small (exports, share emails, reset emails, cleanup). A's throughput limit is irrelevant.
3. No new failure mode, and Redis keeps one job (cache and limits, both safe to lose).
4. I write the retry/backoff/dead-letter logic myself, which is the Day 5 learning goal, and it
   connects to the hand-written asyncio worker.

**What would change my mind:** thousands of jobs per second, many job types needing rich scheduling,
or a team that wants a ready-made dashboard. Then I would use a maintained Redis library **fed from
the outbox**, not enqueued directly from the request.

**Costs I accept:** polling latency (about 1 s; `LISTEN/NOTIFY` later), jobs add write load to the
primary database, and retry logic is mine to get right and test.

### Sketch of the `jobs` table (to refine in builder mode)
`id`, `kind`, `payload` (JSON), `idempotency_key` (UNIQUE), `status` (queued / running / done / dead),
`attempts`, `max_attempts`, `run_after`, `locked_at`, `last_error`, `created_at`, `finished_at`.
A job stuck in `running` past a timeout (worker SIGKILLed) is made claimable again: that is the
at-least-once guarantee.

## 2. The jobs

| Job | Trigger | Idempotency key | Retry policy | What the user sees if it fails for good |
|---|---|---|---|---|
| **Export notes** (zip of Markdown files) | `POST /exports` -> **202 Accepted** + `Location: /exports/{id}`. The export row and its job are created in one transaction. | `export:{user_id}:{export_id}`. The worker writes the file to a fixed path derived from the id, so a re-run overwrites the same file instead of making a second one. Repeat clicks while one is queued or running return the existing export. | 5 attempts, exponential backoff (5 s, 30 s, 2 min...) with jitter. | `GET /exports/{id}` shows `failed` with a plain message ("We couldn't build your export. Try again."). The download link never appears. No half-written zip is served: write to a temp name, then rename. |
| **Share email** | Inside the share transaction (`PUT /notes/{id}/shares/{username}`): insert the `note_shares` row **and** the job row together. | `share-email:{note_id}:{recipient_id}:{role}`. Re-sharing the same note to the same person with the same role does not email twice (known gap: unshare then re-share with the same role also sends nothing). | 5 attempts, backoff with jitter. SMTP errors retry; a malformed address does not (dead at once). | Nothing at the moment of sharing: the share itself already worked. If the email dies, the recipient just doesn't get a notice, but sees the note in their list. The owner is not told (known limitation). The job sits in `dead` for an operator. |
| **Password reset email** | Inside `request_password_reset`: the reset-token row and the job row in one transaction. Replaces today's "commit, then send" (a dual write that loses the email if sending fails). | `reset-email:{reset_token_id}`. | 5 attempts, backoff with jitter. Stop early once the token expires, since a dead link is worse than none. | The user waits for an email that never comes and can request another reset (throttled). The endpoint answers the same either way (no account enumeration), so the *response* never reveals failure. |
| **Cleanup: expired refresh tokens** | Scheduled daily (systemd timer or cron inserts the job). | `cleanup-refresh:{YYYY-MM-DD}`. A second insert for the same day is rejected. | 3 attempts. It is safe to re-run: `DELETE ... WHERE expires_at < now() - grace`. | Nothing user-visible. Expired tokens already cannot be used; they just pile up. Alert on `dead` jobs of this kind. |
| **Cleanup: audit partitions past retention** | Scheduled monthly, after `ensure_audit_partitions`. | `cleanup-audit:{YYYY-MM}`. | 3 attempts. Re-running finds no partition older than N months and does nothing. | Nothing user-visible. Old partitions stay longer than policy. Alert on `dead` jobs of this kind. Safety rules from Day 3 still apply (dry run, never touch current/future/default partition). |

## 3. Problems to solve in the build (so I don't forget)

- **Reset token in the payload.** The database stores only a hash of the raw reset token. The worker needs
  the raw token to build the link, so the payload must contain it. Mitigation: delete or blank the
  payload when the job finishes, give it the same lifetime as the token, never log payloads.
  Alternative to discuss: create the token inside the worker. (Trade-off to decide.)
- **The email must go out only after the transaction commits.** With the Postgres queue the worker
  can't see an uncommitted job, which is exactly what we want.
- **Exactly one export.** At-least-once delivery means the job may run twice (worker killed after
  writing the file but before marking done). The deterministic file path and the status row make a
  second run harmless: that is what "exactly once = idempotent handler" means here.
- **Request ID.** The job payload carries the `request_id` from the original request so worker logs
  join up with API and proxy logs.
- **Dev email goes to Mailpit** (SMTP on a local port, web UI to read the messages).

## 4. Open questions for the build
- Poll interval, or add `LISTEN/NOTIFY` now?
- One worker process with N asyncio consumers (as in my hand-written worker), or several processes? (The `SKIP LOCKED` claim supports both.)
- Does the worker use a separate database role limited to the `jobs` table plus what each job needs?
- Where do export zips live (local volume on the VM for now) and how long are they kept?
