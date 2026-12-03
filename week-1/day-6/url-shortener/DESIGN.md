# URL shortener with analytics: design

- Author: Rishab
- Date: 3.12.26
- Status: draft

Your mentor will ask you to **defend** these choices on Monday, so write down the *why*, not just the *what*.

---

## 1. Requirements

### Functional (what it does)
A user (account) can create shorter links from the larger ones. They can view click counts on their short links. Any unlogged user will be able to click on a link which redirects them to our website and then to the longer original link site.

Users sign up with name, email and password, and log in to get a token (see section 2). Out of scope: see section 6.

### Non-functional (how well it does it)
Clicking and redirection of users to target links is the most used feature. for each url created(shortened) 100s of users will be clicking on the shortened version and the api will have to redirect them to the target link. Redirection is the main priority, so it should be able to redirect the user even if the server is unable to log a click count or update the database or something else.

So the click is recorded **after** the redirect response has been sent (section 3, "Recording clicks"): a slow or failing insert never delays or breaks a redirect.

### Validation
- both http and https links are accepted (any other urls like `javascript:` are invalid). The scheme is checked against an **allow-list** (`http`, `https`, case-insensitive), not a block-list, so `data:`, `JavaScript:` and similar tricks are rejected too.
- The URL must have a host (`https://` alone is invalid).
- max length = **2048** chars. Real URLs with query strings often exceed 200; 2048 is a common limit.
- Links to my own shortener's host are **rejected** (422). Otherwise code A could point to `/B` and B to `/A` (a redirect loop the browser gives up on after ~20 hops), and chains of short links hide where a link really goes.
- Title: 1–100 characters.

---

## 2. API contract

**Auth:** routes marked **(auth)** need the header `Authorization: Bearer <token>`, where the token comes from `POST /login`. The server looks the token up in `sessions` and gets the caller's user id from it; the client **never** sends `owner_id` itself. Missing, unknown or expired token → **401**.

Errors use FastAPI's default shape: `{"detail": "..."}`.

| Method | Path | Request | Success | Errors |
|---|---|---|---|---|
| POST | `/users` | `{name, email, password}` | **201** `{id, name, email, created_at}` (never the password or its hash) | **422** invalid body (bad email, password not 8–128 chars, name length) · **409** email already registered |
| POST | `/login` | `{email, password}` | **200** `{token, expires_at}` | **401** "wrong email or password" (same message for both, so nobody can probe which emails exist) · **422** invalid body |
| POST | `/links` (auth) | `{url, title}` | **201** `{code, short_url, title, target_url, created_at}` | **401** · **422** invalid url (scheme, no host, too long, own host) or invalid body |
| GET | `/links` (auth) | query `?page=1&size=20` (size max 100) | **200** `{items: [{code, short_url, title, target_url, created_at}], page, size}`: the caller's links, newest first (`ORDER BY created_at DESC, id DESC`: the `id` tie-breaker stops links with the same timestamp from repeating or vanishing between pages); no links → `items: []` | **401** · **422** bad page/size |
| GET | `/{code}` | none | **302 Found**, header `Location: <target_url>`, no body; the click is recorded after the response is sent | **404** code not found, or not 8 letters/digits (checked by the path pattern, no database query) |
| GET | `/links/{code}` | none (public) | **200** `{code, short_url, title, target_url, created_at}`: a preview of where the link goes. No owner, no clicks | **404** code not found |
| GET | `/links/{code}/stats` (auth) | optional query `?from=YYYY-MM-DD&to=YYYY-MM-DD` (inclusive, UTC days) | **200** `{code, title, target_url, created_at, total_clicks, by_day: [{date, clicks}]}`: days with no clicks are left out | **401** · **403** not the owner · **404** code not found · **422** bad date or `from` after `to` |
| GET | `/health` | none | **200** `{"status": "ok"}` | **503** if the database is unreachable |

Stats: only the owner may see them. The link keeps working even if its owner's account is deleted, but then its stats can't be accessed by anyone.

Order of checks for stats: **401** (not logged in) → **404** (no such code) → **403** (not yours) → **422** (bad dates). So a logged-in user can learn that a code exists without owning it; that's fine, because `/links/{code}` is public anyway.

The `to` date is inclusive for the user, but the SQL range is **half-open**: `?from=2026-12-01&to=2026-12-03` becomes `clicked_at >= '2026-12-01' AND clicked_at < '2026-12-04'` (UTC). `<= '2026-12-03'` would mean "up to midnight at the *start* of Dec 3" and drop that whole day.

### Decisions
- **Redirect status: 302.** 301 and 308 mean "moved permanently": browsers cache them, so a repeat click goes straight to the target **without reaching our server** and is never counted. Permanent also means a target could never be changed later. 302 and 307 are temporary, so every click reaches us. For a GET they behave the same (307 additionally guarantees the method isn't changed, which only matters for POST); 302 is the most widely used.
- **Same long URL twice: two codes.** Each `POST /links` creates a new link with its own code. Because every link has one owner (`owner_id`), each owner gets their own clicks; a shared code would mix different users' clicks together.
- **Analytics: per link, total plus per day.** One row per click makes both a simple `count(*)` query. All-links-at-once stats are out of scope.
- **Redirects live at the root (`/{code}`)** so short URLs stay short. `/links`, `/health`, `/docs` and `/openapi.json` are also one-segment paths, so:
  - FastAPI tries routes **in the order they're defined**: `/{code}` is registered **last**, after every fixed path.
  - Codes are exactly 8 letters/digits (the CHECK in section 3), so a code can never *be* `links`, `health` or `docs` (4–12 chars, or containing `.`).
  - The `code` path parameter has the same pattern (`^[A-Za-z0-9]{8}$`), so anything else is a 404 without a database query.

### Authentication: login tokens
Like a hotel key card: you prove who you are once at the front desk (email + password), get a card holding a random number the hotel's system links to your room (the token), tap it at every door (every request), and it stops working at checkout (expiry).

**Logging in** (`POST /login`):
1. Find the active user: `WHERE lower(email) = lower($1) AND deleted_at IS NULL`.
2. Check the password: re-run scrypt with the salt and settings stored in `password_hash`, compare with `hmac.compare_digest` (constant time).
3. Create a token: `secrets.token_urlsafe(32)` (32 random bytes ≈ 43 characters, about 10^77 possibilities, so it can't be guessed).
4. Store **only its SHA-256** in `sessions` with the user id and `expires_at = now() + 7 days`.
5. Return the token to the client. This is the only time the server ever sees it in plain form.

If the email doesn't exist, still run scrypt once against a fixed dummy hash before answering 401. Otherwise "unknown email" answers instantly and "wrong password" takes ~0.1 s, and that timing difference tells an attacker which emails are registered.

**Every request after that** (one FastAPI dependency shared by all (auth) routes):
1. Read `Authorization: Bearer <token>`. Missing or not in that form → 401.
2. Hash it with SHA-256 and look it up: `sessions JOIN users ... WHERE token_hash = $1 AND expires_at > now() AND users.deleted_at IS NULL`.
3. No row → 401. Otherwise the row's `user_id` is the caller, and that's what becomes `owner_id` or gets compared with a link's owner.

**Why this design:**
- Not the password on every request: it would travel more often, scrypt would make every request slow (it's slow on purpose), and it can't expire.
- Not a user id from the client: anyone can type someone else's id.
- Only the token's hash is stored: a leaked `sessions` table gives nothing that can be sent as a token. A fast hash (SHA-256) is enough because the token is already fully random; the slow scrypt is only needed for human-chosen passwords that can be guessed.
- Expiry: a stolen token stops working on its own after 7 days.
- A deleted user's tokens stop working at once, because of the `deleted_at IS NULL` check in step 2.
- Tokens must only travel over HTTPS in production; anyone who reads one in transit can use it until it expires.

---

## 3. Database schema

### users
| Column | Type | Null? | Default | Constraints / notes |
|---|---|---|---|---|
| id | BIGINT | NO | identity | PK |
| email | TEXT | NO | — | login identifier. Unique case-insensitively among active users: `CREATE UNIQUE INDEX ON users (lower(email)) WHERE deleted_at IS NULL` (partial index, so a deleted user's email can be reused) |
| password_hash | TEXT | NO | — | `hashlib.scrypt` (stdlib) with a random per-user salt, stored as `scrypt$n,r,p$salt$hash`; never the password itself |
| name | TEXT | NO | — | `CHECK (length(name) BETWEEN 1 AND 100)` |
| created_at | TIMESTAMPTZ | NO | `now()` | |
| deleted_at | TIMESTAMPTZ | YES | — | NULL = active; a timestamp = soft-deleted, and *when* |

### sessions (login tokens)
| Column | Type | Null? | Default | Constraints / notes |
|---|---|---|---|---|
| token_hash | TEXT | NO | — | PK. SHA-256 of the token. The token itself is only ever sent to the client, so a leaked table gives no usable tokens |
| user_id | BIGINT | NO | — | `REFERENCES users(id)` |
| created_at | TIMESTAMPTZ | NO | `now()` | |
| expires_at | TIMESTAMPTZ | NO | — | created_at + 7 days; an expired token → 401 |

### links
| Column | Type | Null? | Default | Constraints / notes |
|---|---|---|---|---|
| id | BIGINT | NO | identity | PK |
| code | TEXT | NO | — (generated by the app, section 5) | **`UNIQUE`**, `CHECK (code ~ '^[A-Za-z0-9]{8}$')` |
| target_url | TEXT | NO | — | `CHECK (length(target_url) <= 2048)` |
| owner_id | BIGINT | NO | — | `REFERENCES users(id)`. Is the id of an active (not deleted) user: checked by the app when the link is created, since a foreign key can't look at `deleted_at`. Users are only soft-deleted, so the referenced row always exists |
| title | TEXT | NO | — | `CHECK (length(title) BETWEEN 1 AND 100)` |
| created_at | TIMESTAMPTZ | NO | `now()` | |

### clicks
| Column | Type | Null? | Default | Constraints / notes |
|---|---|---|---|---|
| id | BIGINT | NO | identity | PK |
| link_id | BIGINT | NO | — | `REFERENCES links(id)` |
| clicked_at | TIMESTAMPTZ | NO | `now()` | stored as an absolute time; "per day" is computed in UTC. The app passes the time the redirect was handled, so the row records the click, not the slightly later insert |

### Recording clicks
- clicks are stored in a separate table containing columns for link_id and click timing.
- Each redirect runs one `INSERT INTO clicks (link_id, clicked_at) VALUES ($1, $2)`. Every click is a **new** row, so concurrent clicks on the same link don't wait for each other's row lock (unlike a counter column, where every click updates the same row).
- The insert runs in a FastAPI **background task**: the 302 is sent first, and the insert runs right after. If it fails, the error is logged and that one click is lost; the redirect has already succeeded.
- The task opens **its own** database connection. Checked in the FastAPI 0.165 source (`fastapi/routing.py`, `request_response`): ordinary `yield` dependencies are cleaned up **after** the response *and* its background tasks have run, so the request's session would in fact still be open; only `Depends(scope="function")` dependencies close before. The task still uses its own session, because this behaviour has changed between FastAPI versions and sharing one session between the route and a later task invites stale state.
- Trade-off: the table grows by one row per click forever (see section 6).

### Indexes (one per frequent query)
- queries for fetching the redirect link (GET /{code}) will run most often. so i can add index on code column of the links table. The `UNIQUE` constraint on `code` already creates that index, so one constraint gives both "no duplicates" and "fast lookup".
- Stats, `WHERE link_id = $1 AND clicked_at >= $from AND clicked_at < $to_plus_one_day GROUP BY day`: `clicks (link_id, clicked_at)`. `link_id` comes first because it's matched with `=`; within one link the rows are then already in time order. This also covers the `link_id` foreign key.
- Listing a user's links, `WHERE owner_id = $1 ORDER BY created_at DESC, id DESC`: `links (owner_id, created_at DESC, id DESC)`, matching the full sort, so no separate sort step. This also covers the `owner_id` foreign key.
- Sign-up and login, `WHERE lower(email) = $1 AND deleted_at IS NULL`: the partial unique index above.
- Auth on every logged-in request, `WHERE token_hash = $1`: the sessions primary key.
- No other indexes, especially on `clicks`: every index is extra work on every insert, and inserting a click happens on every redirect.

---

## 4. Components

```
browser / API client
        │  HTTP, port 8000
        ▼
┌─ docker compose ─────────────────────────────────┐
│  api   FastAPI + uvicorn                         │
│        on start-up: alembic upgrade head         │
│          │  SQL (psycopg)                        │
│          ▼                                       │
│  db    Postgres 18, data kept in a named volume  │
└──────────────────────────────────────────────────┘
```

- **Client**: creates links, follows short links, reads stats; follows the 302 itself.
- **api**: validates input, hashes passwords, issues and checks tokens, generates codes, redirects, and records clicks in a background task after each redirect.
- **db**: stores users, sessions, links and clicks, and enforces uniqueness (codes, emails), foreign keys and CHECK constraints.
- **Migrations (Alembic)**: create and change the schema; run before the api starts serving.
- **docker compose**: starts db, waits until it's healthy, then starts api; one command (`docker compose up`).

---

## 5. Short codes: generation and collisions

| Approach | Collisions? | Guessable? | Same URL → same code? |
|---|---|---|---|
| Random string | Possible, very rare; must be handled | No | No |
| Hash of the URL (shortened) | Possible once truncated | Partly: anyone can hash a known URL | Yes, which conflicts with "two codes" (section 2) |
| Base62 of the row id | Never | **Yes**: codes count up, so anyone can walk through every link | No |

**Chosen: random.**
- the codes should be 8 characters long and can contain all alphabets (upper and lower case) and digits: 62 characters, so **62^8 ≈ 2.2 × 10^14** distinct codes.
- Generated with Python's `secrets` module (made for values that mustn't be guessed), not `random` (predictable).
- No two links can have the same code. the uniqueness is enforced by the database: insert the link; if Postgres rejects it with a unique violation on `code`, generate a new code and retry, up to 5 times, then return 500 and log it. With a million links, a new random code collides with probability about 1 in 200 million, so a retry is almost never needed.
- codes shouldnt be guessable: someone trying codes one after another would otherwise discover private links (shared documents, invite links). With a million links, a random guess hits one about once in 200 million tries.

---

## 6. Edge cases and open questions

**Out of scope (on purpose):**
- Custom aliases, link expiry, editing or deleting links.
- Stats across all of a user's links at once.
- Logging out, password reset, deleting an account through the API.
- Rate limiting (sign-up, login and link creation can be spammed), and checking target URLs for malware or phishing.

**Known limits:**
- Bots and link previews (chat apps fetch a link to show a preview) are counted as clicks.
- A click is lost if its background insert fails or the server stops right after the redirect.
- `clicks` grows forever. At large scale, old clicks could be rolled up into a daily-totals table and deleted.
- Expired sessions are never cleaned up (rows stay in the table).
- `POST /users` answering 409 reveals that an email is registered, unlike login's identical 401. Accepted on purpose: a clear "already registered" is more useful to real users at sign-up, and most sites make the same trade-off. (Avoiding it would need email confirmation: always answer "check your inbox".)
- Passwords are capped at 128 characters so nobody can make the server run scrypt on a huge input.
- `short_url` is built from a configured base URL (e.g. `http://localhost:8000`), which is also the host rejected in validation.
