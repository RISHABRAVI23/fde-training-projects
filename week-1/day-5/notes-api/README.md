# Notes API (PostgreSQL)

The Day 4 Notes API, built to [CONTRACT.md](CONTRACT.md), now storing its data in **PostgreSQL**
with **SQLAlchemy 2** and **Alembic** migrations. The contract is unchanged: all of Day 4's API tests
pass against Postgres without modification.

## One-time setup
1. Start Postgres (from `day-5`): `docker compose up -d`, then wait for `docker compose ps` to show `healthy`.
   It listens on **127.0.0.1:15432** (5432 is reserved by Windows on this machine).
2. Create the databases (once):
   ```
   docker compose exec db psql -U app -d shop -c "CREATE DATABASE notes;" -c "CREATE DATABASE notes_test;"
   ```
3. Point the app at the local database. **`DATABASE_URL` has no default** (a default would put a
   password in the code), so set it in each new terminal (Git Bash):
   ```
   export DATABASE_URL=postgresql+psycopg://app:app_dev_password@127.0.0.1:15432/notes
   ```
   That password is the local Docker one from `compose.yaml`: practice only, never a real password.
4. Create the tables, from this folder, with the repo's `.venv` active:
   ```
   alembic upgrade head
   DATABASE_URL=postgresql+psycopg://app:app_dev_password@127.0.0.1:15432/notes_test alembic upgrade head
   ```

5. Redis (used for caching and rate limits) starts with the same `docker compose up -d` and
   listens on **127.0.0.1:6379**. Set its address in each new terminal:
   ```
   export REDIS_URL=redis://127.0.0.1:6379/0
   ```

## Run
The app **refuses to start** without `JWT_SECRET` (the key that signs access tokens, at least 32
characters), `DATABASE_URL` (setup step 3) or `EXPORT_DIR` (the folder where finished exports are
kept; it is created if missing, and the API and the worker must use the SAME one):
```
export EXPORT_DIR="$PWD/exports"        # Git Bash; exports/ is ignored by git
``` Nothing loads a `.env` file automatically, so set
them in the terminal first:
```
python -c "import secrets; print(secrets.token_urlsafe(48))"   # prints a new random secret
export JWT_SECRET='<paste it here>'                             # Git Bash; lasts for this terminal only
uvicorn notes_api.main:app --reload
SQL_ECHO=1 uvicorn notes_api.main:app --reload     # also print every SQL statement
```
Changing `JWT_SECRET` logs everyone out: tokens signed with the old one stop working.
Tests don't need either: they set their own test-only values.
- Database: `DATABASE_URL`, required (setup step 3). `alembic` needs it too.
- Interactive docs: http://127.0.0.1:8000/docs. Data now **survives restarts**.

## Try it
Easiest in http://127.0.0.1:8000/docs. With curl (Git Bash):
```
curl -s -X POST http://127.0.0.1:8000/auth/register -H "Content-Type: application/json"   -d '{"email": "rishab@example.com", "username": "rishab", "password": "a long password"}'
curl -s -X POST http://127.0.0.1:8000/auth/login -H "Content-Type: application/json"   -d '{"email": "rishab@example.com", "password": "a long password"}'      # copy access_token
TOKEN='<access_token from above>'
curl -s -X POST http://127.0.0.1:8000/notes -H "Content-Type: application/json"   -H "Authorization: Bearer $TOKEN" -d '{"title": "Buy milk", "tags": ["home"]}'
curl -s "http://127.0.0.1:8000/notes?tag=home" -H "Authorization: Bearer $TOKEN"
```
Every `/notes` route needs the token: notes are private to their owner and the users they're shared with.

## The assistant
`POST /assistant/chat` streams an answer from a model. Without one the route answers 503 and everything
else works. How to run it with the stub model and the chat page: `week-3/day-2/chat-ui/README.md`. The
containers do not set any of these variables yet.

| Variable | Meaning |
|---|---|
| `MODEL_PROVIDER` | `stub` (the default), `claude` or `gemini` |
| `MODEL_URL` | stub: its address |
| `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` | the key of the provider you chose. Never commit it |
| `MODEL_NAME` | such as `claude-haiku-5-5` or `gemini-3.5-flash-lite` |
| `MODEL_PRICE_INPUT`, `MODEL_PRICE_OUTPUT`, `MODEL_PRICE_CACHE_WRITE`, `MODEL_PRICE_CACHE_READ` | dollars per million tokens, from the provider's price page. Gemini does not use `CACHE_WRITE` |
| `MODEL_MAX_TOKENS` | optional: the most one reply may use, thinking included (4096) |
| `MODEL_EFFORT` | optional: claude `low` (the default) to `max`, gemini `minimal` to `xhigh` (not every model has all). More effort means more thinking, cost and waiting |

With `claude` or `gemini`, a missing value stops the app at startup. Every request writes one `model_call`
line: model, prompt version, tokens, cost, time to first text, and the provider's id for it. After a call that
broke off, `>=` marks a lower bound. To check a key by hand (this costs money):
`python -m scripts.try_model "What is a token?"`

Every call writes one `notes_api.usage` line with its outcome and token counts. A call that was stopped
or failed has only an estimate, marked `~`.

## Suggested tags and summaries
With `AUTO_TAGGING=on` (the default is `off`), saving a new note or a changed title or body also queues a
`tag_note` job. The worker sends the note's text to the model set up above and stores up to three suggested
tags, a summary and the language in `note_ai`. The owner sees them as `ai` in `GET /notes/{id}`.

**This sends the text of notes to the model's provider**, and every job costs money. On Gemini's free tier
it costs nothing, but Google uses the content to improve its products: use invented notes only. Set the same variables
for the API (which queues) and the worker (which calls the model).

- The reply is checked by `tagging.py`. An invalid one goes back once with the reasons, then the job is `dead`.
- An unreachable or busy model is tried again later, three times in all. A refused or cut-off answer is not.
- Failures are logged and kept in `jobs.last_error`, without any note text. Saving a note never waits or fails.
- Allowed tags: `FIXED_TAGS` in `tagging.py`, plus the author's 50 most used tags.

## The worker (emails and exports)
Slow work does not happen inside a request. The API writes a **job** to the `jobs` table and answers;
a separate process does the work. Start it in its own terminal, with the same `DATABASE_URL` and
`EXPORT_DIR` as the API:
```
python -m notes_api.worker          # Ctrl+C stops it after the jobs it is running finish
```
Optional settings: `WORKER_CONCURRENCY` (default 4), `WORKER_POLL_SECONDS` (default 1), and for real
email `MAIL_HOST`, `MAIL_PORT`, `MAIL_FROM` (without `MAIL_HOST` the "email" is written to the log).
Without a running worker nothing is lost: jobs wait in the table until one starts.
- **Share emails and reset emails** are jobs. The job is saved in the same transaction as the share
  or the reset token, so an email is never sent for something that was rolled back.
- **Exports:** `POST /exports` (see CONTRACT.md 2.18 to 2.20). Run `alembic upgrade head` first.
Look at the queue: `docker compose exec db psql -U app -d notes -c "SELECT kind, status, attempts, last_error FROM jobs ORDER BY created_at DESC LIMIT 10;"`

### Housekeeping jobs (scheduled)
Three jobs keep the database tidy. `python -m notes_api.schedule` only QUEUES them; the worker runs them.
Run it from cron or a systemd timer, as often as you like (hourly is fine): each job's key includes the
date, so it is queued once per day, or once per month for the audit job.
| Job | When | What it does |
|---|---|---|
| `cleanup_tokens` | daily | deletes refresh and password-reset tokens that expired more than 7 days ago |
| `cleanup_jobs` | daily | deletes `done` jobs older than 30 days; wipes the raw reset token from `dead` jobs older than a day (dead jobs are kept: a failed export is shown as failed because of them) |
| `maintain_audit_log` | monthly | creates the next 3 monthly audit partitions, then applies the retention rule |

**Audit retention deletes history permanently, so it is a dry run by default**: it only logs
`would drop (dry run)=[...]`. To really drop months older than the retention period, set
`AUDIT_RETENTION_EXECUTE=1` on the worker (exactly `1`). `AUDIT_RETENTION_MONTHS` (default 12, minimum 3)
sets how long to keep; a month is dropped once it ended more than that many months ago. It refuses to
delete anything while `audit_log_default` holds rows (a sign a month had no partition). Archive first if
you may need the history: nothing here does that.

## Containers (the whole app, with a proxy)
```
cd week-1/day-5/notes-api
JWT_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))") docker compose up -d --build
```
Then: the API through the proxy at http://localhost:8080, and the Mailpit inbox at http://localhost:8025.
Only those two ports exist, both on 127.0.0.1. If Windows refuses one ("access permissions": it reserves port
ranges, listed by `netsh int ipv4 show excludedportrange protocol=tcp`), set `APP_PORT` / `MAILPIT_PORT`. Every `docker compose` command needs `JWT_SECRET` set (any
value works for `ps`, `logs`, `stop`). The image runs as user `app` (uid 10001), not root.
- `migrate` runs `alembic upgrade head` once, then `api` and `worker` start.
- Caddy sends the client's address in `X-Forwarded-For`; uvicorn trusts it only from Caddy (`FORWARDED_ALLOW_IPS`).
- No HTTPS yet: there is no domain. Caddy needs a real domain name to get a certificate.
- `docker compose stop worker` sends SIGTERM: the running job finishes, then it exits (30 s grace, then SIGKILL).
- The worker container has no health check yet: the image's check asks the API port.

## End-to-end test
With the containers running: `python -m pytest e2e`. It registers, logs in, creates, shares, finds the email in
Mailpit, exports and downloads, all through the proxy. Other ports: set `E2E_BASE_URL` and `E2E_MAILPIT_URL`.

## Request ids
Every response carries `X-Request-ID`. Log lines show it as `[id]`, and a job queued by a request keeps it,
so the worker's lines for that job show the same id (`-` means "no request", e.g. the scheduler). To follow
one request: `grep <id>` on the API log and the worker log. The app writes one access line per request (`notes_api.access`: method, path, status, time) carrying the id;
uvicorn's own access line, without the id, is still printed too. Health checks get no app line.

## Resetting a password (development)
Without `MAIL_HOST`, the **worker** (not the API) writes the "email" to its terminal instead, as a
`notes_api.mail` log line:
```
... INFO notes_api.mail to=rishab@example.com subject='Reset your password' link=http://127.0.0.1:8000/reset-password#token=<token>
```
Copy the token (after `#token=`) into `POST /auth/password-reset/confirm` with a `new_password`.
Links point at `APP_BASE_URL` (default `http://127.0.0.1:8000`). Anyone who can read this log can
reset passwords, so this is for development only.

Failed logins are throttled in Redis (5 per email / 20 per IP in 15 minutes). If you lock yourself
out while testing, `docker compose exec redis redis-cli FLUSHDB` (from the folder above) empties the
app's Redis database, counts and cache included. If Redis is down, logins get `503`.

## Sign in with Google (optional)
Off unless configured: without the two variables below, `/auth/google/start` and `/auth/google/callback`
answer `404`, and setting only one of them stops the app at startup.
1. In the Google Cloud console, create an **OAuth client ID** of type *Web application* and register the
   redirect URI `http://localhost:8000/auth/google/callback` (it must match exactly).
2. Set, in the terminal that runs the server (Git Bash; never commit them):
   ```
   export GOOGLE_CLIENT_ID='<from the console>'
   export GOOGLE_CLIENT_SECRET='<from the console>'
   export GOOGLE_REDIRECT_URI='http://localhost:8000/auth/google/callback'   # optional: this is the default
   ```
3. Open `http://localhost:8000/auth/google/start` **in a browser** (not curl or /docs: it's a redirect
   chain). Use `localhost`, not `127.0.0.1`, so the host matches the redirect URI and the flow cookie is sent back.
   On success the browser lands on `APP_BASE_URL` with the refresh cookie set; a frontend would then call `POST /auth/refresh`.
A Google account whose email already has a password account is **refused** (`409 account_exists`), not linked:
see `docs/decisions/0002-no-automatic-account-linking.md`. Tests use a fake Google and need no credentials.

## Making an admin
No API route can change a role (threat model row 12), so an admin is made in the database:
```
docker compose exec db psql -U app -d notes -c "UPDATE users SET role = 'admin' WHERE username = 'rishab';"
```
(run from `day-5`; `role = 'user'` undoes it). It takes effect on that user's next request.
An admin can **delete** any note by id, but can't read, list or edit other people's notes (decision D5).
Each admin delete is logged to the `notes_api.audit` logger with ids only.

## Test
```
python -m pytest -q
```
Needs Postgres and Redis running. Tests empty Redis database 15 (`TEST_REDIS_URL`).
 Tests use the **`notes_test`** database (override with `TEST_DATABASE_URL`)
and empty every table before each test; they never touch `notes`.

A test that tries to reach another computer fails (`blocked_hosts` in `tests/conftest.py`).

### Recorded model replies
`tests/test_recordings.py` replays real replies saved in `tests/fixtures/`: free and offline. A test
whose reply is not recorded yet is **skipped**, with the command that records it.
```
python -m scripts.record_model gemini/bad_key   # free, needs no key
python -m scripts.record_model gemini           # all Gemini cases: needs GEMINI_API_KEY, asks first
```
- After changing a prompt, the model or the token limit, the replay fails with "record it again". That is meant:
  an old answer proves nothing about a new question.
- Only an allowed list of fields is saved: no key, ids, headers or request text. The reply's own text is
  saved, so **record invented notes only** (they are in `tests/recordings.py`), and read a file before
  committing it.
- A replay tests our code, not the model: it cannot notice that a model now answers differently.

## Secret scanning
- **Before each commit:** the gitleaks pre-commit hook blocks a commit that contains a secret.
- **On every pull request:** the CI `secrets` job scans the repo's **full** git history.
- **By hand** (install once: `winget install Gitleaks.Gitleaks`), from the repo root:
  ```
  gitleaks git --redact -v .
  ```
  `--redact` hides the secret values in the output. If it finds a real secret, **rotate it first**
  (make a new one, retire the old one): removing it from git doesn't un-leak it.
Findings so far: `week-2/day-2/SECURITY_FINDINGS.md`.

## Migrations
| Command | Does |
|---|---|
| `alembic upgrade head` | apply every migration not yet applied |
| `alembic downgrade -1` / `base` | undo the last one / all of them |
| `alembic current` | which migration the database is at |
| `alembic revision --autogenerate -m "..."` | **draft** a migration from model changes: always read and fix it before applying |
| `alembic upgrade head --sql` | print the SQL instead of running it |

## Layout
| File | Role |
|---|---|
| `notes_api/db.py` | engine, sessions, ORM tables (`users`, `notes`, `tags`, `note_tags`, `note_shares`, `refresh_tokens`, `password_reset_tokens`, `social_identities`) |
| `notes_api/redis_client.py` | the Redis connection (`REDIS_URL`) |
| `notes_api/cache.py` | caches single notes for 60 s; permissions are never cached |
| `notes_api/store_pg.py` | the Postgres stores: same methods as the in-memory ones, eager loading, ILIKE escaping, upserted tags |
| `notes_api/store.py` | the `User`/`Note` dataclasses, the `UserRepo`/`NoteRepo` Protocols, the original in-memory stores |
| `notes_api/deps.py` | one session per request, the stores, `current_user` (401), validated body (after auth) |
| `notes_api/routers/` | the HTTP routes (`auth.py`, `notes.py` including the share routes) |
| `notes_api/permissions.py` | who may read, edit, delete or share a note: pure functions, the table in CONTRACT.md |
| `notes_api/services.py` | the rules about notes and accounts, including 404-vs-403 (D1); no HTTP, no SQLAlchemy |
| `notes_api/security.py` | password hashing, access tokens (JWT), random-token helpers (refresh, reset) |
| `notes_api/throttle.py` | the rules for failed-login and reset-request limits, plus an in-memory store for them |
| `notes_api/redis_throttle.py` | the same limits stored in Redis, which the app uses |
| `notes_api/rate_limit.py`, `token_bucket.lua` | the per-user request limit |
| `notes_api/google.py` | sign in with Google: the PKCE authorization-code flow and every ID-token check; no FastAPI |
| `notes_api/assistant.py` | relays one model reply to one browser: heartbeats, cancelling, usage |
| `notes_api/model_client.py` | the `ModelClient` Protocol, the stub client, and what all clients share: timeouts, retries before the first event only |
| `notes_api/metered_client.py` | what paid providers share: retries, and one record per call with its cost |
| `notes_api/claude_client.py`, `gemini_client.py` | per provider: the request, and its events translated to our contract |
| `notes_api/tagging.py`, `model_factory.py` | suggested tags: the prompt's data, checking the reply, one repair; which client the settings ask for |
| `notes_api/model_settings.py`, `prompts/` | which model and at what price; the prompts, one file per version |
| `notes_api/stream_contract.py` | the events of a streamed answer (a copy of `week-3/day-2/stream_contract.py`) |
| `notes_api/mailer.py` | sending email; for now `LogMailer` writes it to the `notes_api.mail` log |
| `notes_api/main.py`, `schemas.py`, `errors.py` | the app and its 413/415 middleware, Pydantic models, the error shape |
| `migrations/` | Alembic: `env.py` reads `DATABASE_URL`; `versions/` holds the migrations |
| `tests/test_query_count.py` | the **N+1 guard**: listing must take the same number of queries for 5 or 20 notes |

## The N+1 check
With default (lazy) loading, `GET /notes` ran **14 queries for 5 notes and 45 for 20**:
one `note_tags` query per note, one `tags` query per distinct tag and one `users` query per author.
`PgNoteStore` now eager-loads (`joinedload(author)`, `selectinload(tag_links).joinedload(tag)`):
**3 queries** whatever the page size: the page (joined with users), the `count`, and all tag links + tags.

## Known limitations
- Timestamps and uuid7 ids are made in Python, not the database: several app servers would need synced clocks.
- `total` costs a second `COUNT` query on every list call (expensive at millions of rows).
- Tags that no note uses any more are never deleted.
- Tests empty the tables (TRUNCATE) before each test: simple, but slower than rolling back a transaction per test.
- A chunked request without `Content-Length` still reaches the 413 check only after auth (from Day 4).
