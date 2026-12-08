# Notes API: contract

Version: v1    Base URL: http://127.0.0.1:8000

**Access model:** notes are **public**: anyone can read them, with no identity needed. Only the note's
**author** can edit or delete it. Writes identify the user with an **access token** in the
`Authorization: Bearer <token>` header, obtained from `POST /auth/login` (section 6).
(Week 2 Day 2, phase 1. Sharing and private notes come in a later phase.)

## 1. The Note resource

| Field | Type | Set by | Required on create? | Rules / limits |
|---|---|---|---|---|
| id | UUID string (uuid7) | server | n/a | uuid7: same size as uuid4, but starts with a timestamp, so sorting by id = sorting by creation time |
| author | string (a username) | server, from the access token of the request that created the note | n/a (sending it in the body → 422, as an unknown field) | never changes. The author's **user ID is never shown** in any note response. |
| title | string | client | yes | 1–75 characters; whitespace-only titles are rejected (422) |
| body | string | client | no (defaults to `""`) | max 300 characters |
| tags | list of strings | client | no (defaults to `[]`) | max 10 tags; each tag 1–30 characters, not whitespace-only; stored **lowercase**; duplicates removed after lowercasing (`["Work", "work"]` → `["work"]`), keeping the first occurrence's position |
| created_at | ISO 8601 UTC datetime string, e.g. `"2026-11-28T10:15:00Z"` | server | n/a | |
| updated_at | same format as created_at | server | n/a | equals created_at when the note is created |

Example note:
```json
{
  "id": "0193a5c3-1d2e-7f4a-8b5c-6d7e8f9a0b1c",
  "author": "rishab",
  "title": "Buy milk",
  "body": "2 litres, Cow milk",
  "tags": ["shopping", "home"],
  "created_at": "2026-11-28T10:15:00Z",
  "updated_at": "2026-11-28T10:15:00Z"
}
```

## 2. Endpoints

| Endpoint | Needs an access token? |
|---|---|
| `POST /auth/register`, `POST /auth/login` | no |
| `POST /auth/refresh`, `POST /auth/logout` | no (they use the refresh-token **cookie** instead) |
| `POST /auth/logout-all` | yes |
| `GET /notes`, `GET /notes/{id}` | no (public) |
| `POST /notes` | yes |
| `PATCH /notes/{id}`, `DELETE /notes/{id}` | yes, and it must be the note's author |

**Order of checks** for requests that need a token (the first failing check decides the response):
413 / 415 → `401 unauthenticated` → `422 validation_error` → `404 note_not_found` → `403 not_author`.

### 2.1 Create a note
`POST /notes`
- Header: `Authorization: Bearer <access token>` (required).
- Request body: `title` (required), `body`, `tags`. Any other field is rejected (section 4).
- Success: `201 Created`, header `Location: /notes/<id>`, body: the full note, with `author` = the caller's username.
- Errors:
  - token missing, malformed, tampered, expired, or for an unknown user → `401 unauthenticated`
  - malformed JSON → `422 validation_error`
  - missing title, wrong type, too long, unknown field → `422 validation_error`
  - request body too large → `413 payload_too_large`
  - Content-Type is not `application/json` → `415 unsupported_media_type`

### 2.2 Get one note
`GET /notes/{id}`
- Success: `200 OK`, body: the note.
- Errors:
  - no note with that id → `404 note_not_found`
  - id is not a valid UUID → `422 validation_error` (the same applies to PATCH and DELETE)

### 2.3 List notes
`GET /notes`
- Query parameters (filters go in the query string, never in a JSON body: GET has no body):

  | Name | Type | Default | Rules |
  |---|---|---|---|
  | offset | int | 0 | must be ≥ 0. Past the end → 200 with empty `items` |
  | limit | int | 20 | must be 1–100; outside that range → 422 (never silently capped) |
  | q | string | none | a note matches if `q` appears in its title **or** body, case-insensitive (substring match) |
  | tag | string, repeatable: `?tag=a&tag=b` | none | lowercased before matching (tags are stored lowercase); duplicates ignored |
  | author | string | none | exact username match, case-insensitive. An unknown username → 200 with empty `items` (not 404) |

- Filtering and sort order:
  - `q`, `tag` and `author` can be combined: a note must pass **every** filter given.
  - Without `tag`: **newest first** by `created_at`; ties broken by `id`, descending.
  - With `tag`: only notes with **at least one** of the given tags are returned. They are sorted by the
    **number of matching tags, most first** (all tags match → first, one fewer → next, and so on).
    Within the same number of matches: **newest first** by `created_at`; ties broken by `id`, descending.
  - Example: `?tag=work&tag=urgent&tag=q4` → notes with all 3 tags, then notes with 2 of them, then notes with 1.
    Notes with none of the 3 tags are not returned.
- Success: `200 OK`, body:
  ```json
  { "items": [ ...notes... ], "offset": 0, "limit": 20, "total": 137 }
  ```
  `total` = the number of notes matching the filters (not just this page).
- Empty result: `200 OK` with `"items": []` and `"total": 0`.
- Errors: invalid query values (offset < 0, limit out of range) → `422 validation_error`.

### 2.4 Update a note
`PATCH /notes/{id}`
- Header: `Authorization: Bearer <access token>` (required), and it must belong to the note's author.
- Request body: any of `title`, `body`, `tags`. Every field is optional. Fields that are left out are unchanged. Same rules as on create.
- `tags`, when sent, **replaces** the whole list (`[]` clears it).
- `updated_at` is set to the current time; `created_at` never changes.
- Success: `200 OK`, body: the updated note.
- Errors:
  - `401 unauthenticated` (token missing or invalid)
  - `403 not_author` (the note exists, but the caller isn't its author)
  - `404 note_not_found`
  - `422 validation_error`
  - empty body `{}` is **not** an error: `200 OK` with the unchanged note, and `updated_at` stays the same.
    (The same applies when every field sent equals its current value.)

### 2.5 Delete a note
`DELETE /notes/{id}`
- Header: `Authorization: Bearer <access token>` (required), and it must belong to the note's author.
- Success: `204 No Content`, no body.
- Errors: `401 unauthenticated`, `403 not_author`, `404 note_not_found`, `422 validation_error` (bad id).
- Deleting the same note again: `404 note_not_found`.

### 2.6 Register
`POST /auth/register`
- No token needed.
- Request body: `{"email": "...", "username": "...", "password": "..."}`. Any other field is rejected.
- Success: `202 Accepted`, body: `{"message": "If this email can be registered, the account is ready. Log in to continue."}`
  - **The same response whether or not the email already has an account**, so the endpoint can't be used
    to find out which emails are registered (threat model row 5, decision D7). If the email is taken,
    nothing is created or changed.
- Errors:
  - username taken (compared case-insensitively) → `409 username_taken`
    (usernames are public anyway: every note shows its author's)
  - invalid email, username or password, missing field, unknown field, malformed JSON → `422 validation_error`
  - `413` / `415`, as for notes

### 2.7 Log in
`POST /auth/login`
- No token needed.
- Request body: `{"email": "...", "password": "..."}`. Any other field is rejected.
- Success: `200 OK`, body:
  ```json
  {"access_token": "<JWT>", "token_type": "bearer", "expires_in": 900}
  ```
  plus a **refresh-token cookie** (section 6), which starts a new token family (one login on one device):
  ```
  Set-Cookie: refresh_token=<random>; HttpOnly; Secure; SameSite=Strict; Path=/auth; Max-Age=1209600
  ```
- Errors:
  - unknown email **or** wrong password → `401 invalid_credentials`, with **exactly the same body** in both cases
    (and similar timing: an unknown email still runs a password-hash check)
  - missing field, unknown field, malformed JSON → `422 validation_error`
  - `413` / `415`, as for notes

### 2.8 Refresh the access token
`POST /auth/refresh`
- No access token needed: the browser sends the `refresh_token` cookie by itself.
- Request body: `{}`. The `Content-Type` must be `application/json` (part of the CSRF defence, see
  `docs/decisions/0001-token-storage.md`). The body itself is ignored.
- Success: `200 OK`, the same body as login (a new access token) and a **new** `refresh_token` cookie.
  The old refresh token is now used up.
- Errors: `401 invalid_refresh_token` for **every** failure (no cookie, unknown, expired, revoked, or reused),
  and the response clears the cookie. Reuse more than **30 seconds** after the token was first used also
  **revokes its whole family**: every device that logged in with that same login must log in again.
- A token reused **within 30 seconds** is treated as a network retry: it succeeds, and the replacement
  issued the first time is cancelled.

### 2.9 Log out (this device)
`POST /auth/logout`
- No access token needed (so a user whose access token has expired can still log out).
- Request body: `{}` with `Content-Type: application/json`.
- Revokes the family of the `refresh_token` cookie, if there is one, and clears the cookie.
- Always `204 No Content`, even with no cookie or an unknown one: logging out twice is not an error.

### 2.10 Log out everywhere
`POST /auth/logout-all`
- Header: `Authorization: Bearer <access token>` (required).
- Request body: `{}` with `Content-Type: application/json`.
- Revokes **every** refresh token of the user (every device) and clears this device's cookie.
- Success: `204 No Content`. Errors: `401 unauthenticated`.
- Access tokens already issued keep working until they expire (at most 15 minutes).

## 3. Errors

Every error, including validation errors, has this shape:
```json
{"error": {"code": "<snake_case>", "message": "<human-readable text>", "details": []}}
```
`details` is always present. `validation_error` lists each bad field in it (`{"field": ..., "problem": ...}`); every other error has `"details": []`.

| Status | code | When |
|---|---|---|
| 401 | `unauthenticated` | a write without a valid access token |
| 401 | `invalid_credentials` | `POST /auth/login` with an unknown email or a wrong password (same response for both) |
| 401 | `invalid_refresh_token` | `POST /auth/refresh` without a usable refresh-token cookie (same response for every reason) |
| 403 | `not_author` | PATCH or DELETE on someone else's note |
| 404 | `note_not_found` | no note with that id |
| 404 | `not_found` | the path doesn't exist |
| 405 | `method_not_allowed` | e.g. `PUT /notes/{id}` |
| 413 | `payload_too_large` | request body over the size limit |
| 409 | `username_taken` | `POST /auth/register` with a username that already exists |
| 415 | `unsupported_media_type` | POST or PATCH with a Content-Type other than `application/json` |
| 422 | `validation_error` | bad JSON, missing or invalid fields, unknown fields, bad query values |
| 500 | `internal_error` | an unhandled server error (no internal details leaked) |

## 4. Other rules
- Unknown fields in a request body: **rejected** (422).
- Max request body size: **4 KB (4,096 bytes)**. Larger → `413 payload_too_large`.
  (Why not 300: the *largest valid* note is title 75 + body 300 + 10 tags × 30 characters, plus JSON syntax,
  and non-English characters take up to 4 bytes each in UTF-8. A 300-byte limit would reject valid notes.)
- Content-Type for POST and PATCH must be `application/json`; anything else → `415 unsupported_media_type`.
- Storage: in memory. All data is lost when the server restarts.
- Known limitation: offset pagination can skip or repeat notes if notes are added or deleted while a client is paging. Accepted because notes don't change often.

## 5. Full examples

### Example 1: create a note
Request:
```
POST /notes HTTP/1.1
Content-Type: application/json
Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...

{"title": "Buy milk", "body": "2 litres, Cow milk", "tags": ["Shopping", "home", "shopping"]}
```
Response:
```
HTTP/1.1 201 Created
Content-Type: application/json
Location: /notes/0193a5c3-1d2e-7f4a-8b5c-6d7e8f9a0b1c

{"id": "0193a5c3-1d2e-7f4a-8b5c-6d7e8f9a0b1c", "author": "rishab", "title": "Buy milk", "body": "2 litres, Cow milk",
 "tags": ["shopping", "home"], "created_at": "2026-11-28T10:15:00Z", "updated_at": "2026-11-28T10:15:00Z"}
```
(The tags were lowercased and the duplicate `shopping` removed. The user ID is **not** in the response.)

### Example 2: create with a missing title
Request:
```
POST /notes HTTP/1.1
Content-Type: application/json
Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...

{"body": "no title here"}
```
Response:
```
HTTP/1.1 422 Unprocessable Content
Content-Type: application/json

{"error": {"code": "validation_error", "message": "Request body is invalid.",
           "details": [{"field": "title", "problem": "required"}]}}
```

### Example 3: editing someone else's note
Request (the caller is `priya`; the note's author is `rishab`):
```
PATCH /notes/0193a5c3-1d2e-7f4a-8b5c-6d7e8f9a0b1c HTTP/1.1
Content-Type: application/json
Authorization: Bearer <priya's access token>

{"title": "Hacked"}
```
Response:
```
HTTP/1.1 403 Forbidden
Content-Type: application/json

{"error": {"code": "not_author", "message": "Only the author can edit this note.", "details": []}}
```

## 6. Users

### The User resource
| Field | Type | Set by | Rules |
|---|---|---|---|
| id | UUID string (uuid7) | server | internal. Appears only inside the user's own access token (`sub`). It is **no longer a credential**: knowing it proves nothing. |
| email | string | client | contains exactly one `@` with text on both sides, at most 254 characters. Stored **lowercase**. Unique. Never shown in any response. |
| username | string | client | 3–20 characters: lowercase letters, digits and `_`. Input is lowercased first, so `Rishab` is stored as `rishab`. Unique. Public (shown as note authors). |
| password | string | client | 8–128 characters. Never stored: only its **Argon2id hash** is. |
| role | `user` or `admin` | server | every new account is `user`. Never set from a request body. |
| created_at | ISO 8601 UTC datetime string | server | |

### How authentication works
1. `POST /auth/login` with email and password returns an **access token**: a JWT signed with HS256.
2. Every write sends it: `Authorization: Bearer <token>`.
3. The server checks, in this order: the header is `Bearer <token>` → the algorithm is HS256 (fixed by the
   server, never read from the token) → the **signature** → `exp` (not expired) → `iss` and `aud`
   (both `notes-api`) → the user in `sub` still exists. Any failure → `401 unauthenticated`.
4. The token expires after **15 minutes** (decision D2). The client then calls `POST /auth/refresh`.

### Refresh tokens
- 32 random bytes (`secrets.token_urlsafe(32)`), sent only in the `refresh_token` cookie
  (`HttpOnly; Secure; SameSite=Strict; Path=/auth`), never in a response body.
- The server stores only their **SHA-256 hash**.
- Each one lasts **14 days** and works **once** (rotation). A **family** is every token descended from
  one login; revoking a family logs out that one device.
- Where the frontend keeps each token, and why: `docs/decisions/0001-token-storage.md`.

### Not supported (deliberately)
- Renaming or deleting a user, or listing users. Authors therefore never change, and notes are never orphaned.

### Known security limitations (phases 1 and 2)
- An access token can't be revoked: a stolen one works until it expires (at most 15 minutes),
  even after logout or logout-all.
- A thief who uses a stolen refresh token within 30 seconds of the real client gets through (the grace window).
- No absolute session limit: each refresh grants another 14 days, so an active user stays logged in indefinitely.
- Used and revoked refresh-token rows are never deleted yet (a clean-up job comes with background jobs).
- No login throttling yet (phase 4): passwords can be guessed at full speed, slowed only by Argon2id.
- Emails are not verified (no email delivery yet). Two consequences:
  - **Registration still reveals which emails exist**, through the username: register
    `{victim@x, new_name}` (always 202), then `{other@y, new_name}`. A `409` means the first call created
    an account, so the victim's email was free; a `202` means it was already registered.
  - **Email squatting:** anyone can register someone else's unused email, and the real owner then
    can't use it. Both are fixed by not creating a usable account until the email link is clicked
    (with email delivery, Friday).
- Tokens travel in a header in plain text, so they are only safe over HTTPS (this local build uses plain HTTP).
- Users created before accounts existed have no password and can't log in.

---

## Original notes (my first draft, kept as written)

`Note:`

Has the following fields:
ownerid: str
noteid: int(uuid)
created_at:datetime
updated_at:datetime
title:str (max 75 characters)
body:str (max 300 characters)
tags: list[str]


`Routes/Endpoints:`

/notes/ : POST  req_body = {json dict with fields of note}
/notes/{noteid} (or /notes?noteid={}): GET
/notes/ (or /notes?userid={}): GET (for the first option just pass the filters in a json request)
/notes/{noteid} : PATCH
/notes/{noteid} : DELETE


`Other decisions`
IDs will be UUIDs
Offset pagination since notes arent added frequently. limit = 20. response obj = {items:[...], offset: num, limit: 20, total: num}
Title, body and username search. case-insensitive except for username search
Tag filters can have multiple tags, first sort by giving priority to notes having all tags then all the rest have same priority.
Chronological order (created at date/time)
error_body = {"error": {"code": "...", "message": ...}}
reject the request in case of unknown fields passed.
max 300 characters body, title max 75 chars
