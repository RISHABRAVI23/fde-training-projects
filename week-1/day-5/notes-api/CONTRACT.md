# Notes API: contract

Version: v1    Base URL: http://127.0.0.1:8000

**Access model:** notes are **private**. A note is visible only to its **owner** (author) and to the users
it is **shared** with, as `viewer` or `editor`. Every `/notes` request identifies the user with an
**access token** in the `Authorization: Bearer <token>` header, obtained from `POST /auth/login` (section 6).
(Week 2 Day 2, phase 3. Before phase 3, notes were public: **breaking change**, see "Who can do what".)

### Who can do what

| Action | Owner | Editor | Viewer | Admin (not shared with them) | Anyone else |
|---|---|---|---|---|---|
| Read: `GET /notes/{id}`, and the note appears in `GET /notes` | ✅ | ✅ | ✅ | `404` | `404` |
| Edit: `PATCH /notes/{id}` | ✅ | ✅ | `403` | `404` | `404` |
| Delete: `DELETE /notes/{id}` | ✅ | `403` | `403` | ✅ (moderation; logged) | `404` |
| Manage shares: `/notes/{id}/shares...` | ✅ | `403` | `403` | `404` | `404` |

- **404 or 403?** (threat model D1) If you can't even *read* a note, every request about it gets
  `404 note_not_found`, exactly like a note that doesn't exist, so nobody learns which ids exist.
  If you can read it but not do this action, the answer is `403 forbidden`.
- **Admins** (threat model D5) may delete any note, but can't read, list or edit other people's notes.
  An admin deletes by id (e.g. an id a user reported). Each such delete is written to the
  `notes_api.audit` log with the admin's id and the note's id only.
- A share is for **one user**. Editors and viewers can't share further; only the owner can.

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
| `POST /auth/register`, `POST /auth/login`, `POST /auth/password-reset/...` | no |
| `POST /auth/refresh`, `POST /auth/logout` | no (they use the refresh-token **cookie** instead) |
| `POST /auth/logout-all` | yes |
| every `/notes...` route | yes; what you may do depends on the table above |
| every `/exports...` route | yes; you only ever see your own exports |
| `POST /assistant/chat` | yes |

**Order of checks** for requests that need a token (the first failing check decides the response):
413 / 415 → `401 unauthenticated` → `422 validation_error` → `404 note_not_found` (including "you can't
see it") → `403 forbidden` → (share routes only) `404 user_not_found` → `422 cannot_share_with_owner`.
So only a note's owner can learn from a share route whether a username exists.

### 2.1 Create a note
`POST /notes`
- Header: `Authorization: Bearer <access token>` (required).
- Request body: `title` (required), `body`, `tags`. Any other field is rejected (section 4).
- Success: `201 Created`, headers `Location: /notes/<id>` and `ETag: "1"`, body: the full note, with `author` = the caller's username.
- Errors:
  - token missing, malformed, tampered, expired, or for an unknown user → `401 unauthenticated`
  - malformed JSON → `422 validation_error`
  - missing title, wrong type, too long, unknown field → `422 validation_error`
  - request body too large → `413 payload_too_large`
  - Content-Type is not `application/json` → `415 unsupported_media_type`

### 2.2 Get one note
`GET /notes/{id}`
- Header: `Authorization: Bearer <access token>` (required). The caller must be able to read the note.
- Success: `200 OK`, header `ETag: "<version>"` (the note's version, e.g. `"3"`), body: the note.
  Send that ETag back in `If-Match` when you edit (section 2.4).
- Errors:
  - `401 unauthenticated`
  - no note with that id, **or one the caller can't read** → `404 note_not_found`
  - id is not a valid UUID → `422 validation_error` (the same applies to PATCH and DELETE)

The response is the note plus `ai`, what a model suggested for it:

    "ai": {"tags": ["work"], "summary": "At most 40 words.", "language": "en"}

- `ai` is `null` for everyone but the owner, while auto-tagging is off, and until a model has read the note's
  current title and body (some seconds after a change, or never if the model gave no usable answer).
- It may be wrong, and it is plain text, not HTML. `ai.tags` are suggestions: the note's own `tags` are never changed.
- The `ETag` is the version of the note itself. `ai` can appear without the `ETag` changing.
- `ai` appears only here, not in lists or in the answers to `POST` and `PATCH`.

### 2.3 List notes
`GET /notes`
- Header: `Authorization: Bearer <access token>` (required).
- Only notes the caller can read are listed: their own and those shared with them. The filters below
  narrow that set further (`author=priya` → priya's notes **that you can see**). Admins see no extra notes.
- Query parameters (filters go in the query string, never in a JSON body: GET has no body):

  | Name | Type | Default | Rules |
  |---|---|---|---|
  | offset | int | 0 | must be ≥ 0. Past the end → 200 with empty `items` |
  | limit | int | 20 | must be 1–100; outside that range → 422 (never silently capped) |
  | q | string | none | **full-text search** on title and body (changed on Week 2 Day 3: it used to be a substring match). Matches whole **words**, ignoring case and word endings (`runs` finds `running`), not fragments (`mil` does not find `milk`). Filler words (`the`, `and`) are ignored. All words must match. A `"quoted phrase"` must appear in that order; `-word` excludes a word. Any text is accepted and never an error. Blank = no search. English only |
  | tag | string, repeatable: `?tag=a&tag=b` | none | lowercased before matching (tags are stored lowercase); duplicates ignored |
  | author | string | none | exact username match, case-insensitive. An unknown username → 200 with empty `items` (not 404) |

- Filtering and sort order:
  - `q`, `tag` and `author` can be combined: a note must pass **every** filter given.
  - Without `tag` and without `q`: **newest first** by `created_at`; ties broken by `id`, descending.
  - With `q`: **best match first** (a word in the title counts more than one in the body); equally good
    matches are newest first. With `tag` too, the number of matching tags (below) is compared first.
  - With `q`, every item also has `snippet`: an excerpt of the title and body with the matched words wrapped in
    `«` `»`, e.g. `"fresh «milk» from the market"`. It is **plain text, not HTML**: show it as text, or escape it
    first and then style the `«` `»`. Without `q` the `snippet` key is absent. Single-note responses never have it.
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
- Errors: `401 unauthenticated`; invalid query values (offset < 0, limit out of range) → `422 validation_error`.

### 2.4 Update a note
`PATCH /notes/{id}`
- Header: `Authorization: Bearer <access token>` (required). The caller must be the owner or an editor.
- Header: `If-Match: "<version>"` (required): the version you read, i.e. the `ETag` from `GET /notes/{id}` or from the
  last response. It must be a quoted positive integer (`"3"`). `*` and weak ETags (`W/"3"`) are not supported.
- Request body: any of `title`, `body`, `tags`. Every field is optional. Fields that are left out are unchanged. Same rules as on create.
- `tags`, when sent, **replaces** the whole list (`[]` clears it).
- `updated_at` is set to the current time; `created_at` never changes.
- Every real change raises the version by 1. If someone else changed the note after you read it, nothing is
  written and you get `412`: GET the note again, re-apply your edit, and send the new ETag.
- Success: `200 OK`, header `ETag: "<new version>"`, body: the updated note.
- Errors:
  - `401 unauthenticated` (token missing or invalid)
  - `400 invalid_if_match` (header present but not a quoted positive integer, including an empty one)
  - `428 precondition_required` (no `If-Match` header). Checked before permissions, so it reveals nothing about the note.
  - `412 precondition_failed` (the note's version is not the one you sent; the response carries the current `ETag`)
  - `503 temporarily_unavailable` (the database kept aborting the edit because of other simultaneous changes, after
    3 attempts; nothing was saved; has `Retry-After: 1`)
  - `403 forbidden` (the caller can read the note but only as a viewer)
  - `404 note_not_found` (no such note, or the caller can't read it)
  - `422 validation_error`
  - empty body `{}` is **not** an error: `200 OK` with the unchanged note, and `updated_at` stays the same.
    (The same applies when every field sent equals its current value.)

### 2.5 Delete a note
`DELETE /notes/{id}`
- Header: `Authorization: Bearer <access token>` (required). The caller must be the owner or an admin.
- Success: `204 No Content`, no body. The note's shares are deleted with it.
- Errors: `401 unauthenticated`, `403 forbidden` (an editor or viewer), `404 note_not_found`,
  `422 validation_error` (bad id).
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
  - too many failed logins → `429 too_many_attempts`, with a `Retry-After: <seconds>` header (see below)
  - missing field, unknown field, malformed JSON → `422 validation_error`
  - `413` / `415`, as for notes
- **Throttling** (threat model row 4). Only *failed* logins count:
  - **5 failures for one email** within any 15 minutes → further logins for that email get `429`, even
    with the right password, until the oldest failure is 15 minutes old.
  - **20 failures from one IP address** within any 15 minutes → `429` for every email from that address.
  - Emails **without** an account are counted exactly the same, so `429` reveals nothing about accounts.
  - A successful login clears that email's failures (not the IP's).
  - The IP is the connection's address; `X-Forwarded-For` is ignored (anyone can send it).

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

### 2.11 List a note's shares
`GET /notes/{id}/shares`
- Header: `Authorization: Bearer <access token>` (required). Owner only.
- Success: `200 OK`, body: `{"items": [{"username": "priya", "role": "editor"}, ...]}`, by username A–Z.
  The owner is never listed.
- Errors: `401`, `403 forbidden` (editor or viewer), `404 note_not_found`.

### 2.12 Share a note, or change a share's role
`PUT /notes/{id}/shares/{username}`
- Header: `Authorization: Bearer <access token>` (required). Owner only.
- Request body: `{"role": "viewer"}` or `{"role": "editor"}`. No other field or value.
- Already shared with that user: the role is **replaced** (PUT sets the share to exactly this).
- `username` is matched case-insensitively.
- Success: `204 No Content`.
- Errors: `401`, `403 forbidden`, `404 note_not_found`, `404 user_not_found`,
  `422 validation_error` (bad role), `422 cannot_share_with_owner` (the username is the owner's), `415`.

### 2.13 Stop sharing
`DELETE /notes/{id}/shares/{username}`
- Header: `Authorization: Bearer <access token>` (required). Owner only.
- Success: `204 No Content`, also when the note wasn't shared with that user (nothing to remove).
- Errors: `401`, `403 forbidden`, `404 note_not_found`, `404 user_not_found`.

### 2.14 Request a password reset
`POST /auth/password-reset/request`
- No token needed. Request body: `{"email": "..."}`.
- Success: **always** `202 Accepted` with
  `{"message": "If an account has this email, a reset link has been sent to it."}`,
  whether or not an account has that email (threat model row 5).
- If it does, a link valid for **30 minutes** is "emailed". Until real email exists (Friday), the
  email is written to the server log (`notes_api.mail`). The link is
  `<APP_BASE_URL>/reset-password#token=<token>`: the token is after `#`, which browsers never send
  to a server, so it doesn't leak through access logs or the `Referer` header.
- At most **3 emails per address per hour**. Further requests still get the same `202`, but no email.
- Errors: `422 validation_error` (bad email), `413` / `415`.

### 2.15 Set a new password
`POST /auth/password-reset/confirm`
- No token needed. Request body: `{"token": "<from the link>", "new_password": "..."}`
  (`new_password`: same rules as at register).
- Success: `204 No Content`. In one step: the password is changed, this token **and every other unused
  reset token** of the account stop working, and **every refresh token is revoked**: all devices are
  logged out (decision D6). This device's refresh cookie is cleared too.
- Errors:
  - unknown, already used, or expired token → `400 invalid_reset_token` (the same for every reason)
  - `422 validation_error` (e.g. a 7-character password; the token is **not** used up)

### 2.16 Start signing in with Google
`GET /auth/google/start`
- No token needed. Optional: only exists when `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are set
  (README, "Sign in with Google"). Otherwise it answers `404 not_found`, like a path that doesn't exist.
- Success: `302 Found` to Google's sign-in page (OAuth 2.0 authorization code flow with PKCE S256,
  scope `openid email`). The browser is also given a **flow cookie** `google_login`:
  `HttpOnly; Secure; SameSite=Lax; Path=/auth/google; Max-Age=600`, holding the random `state`,
  PKCE verifier and `nonce` of this attempt. `Lax`, not `Strict`: the way back from google.com is
  a top-level navigation, and a `Strict` cookie would not be sent with it.
- The person has **10 minutes** to finish at Google. Starting again in the same browser replaces the cookie,
  so an older tab's attempt then fails the state check.

### 2.17 Finish signing in with Google
`GET /auth/google/callback?code=...&state=...`
- Google sends the browser here. No token needed; the flow cookie from 2.16 is required.
- Checks, in order: the flow cookie is present and well-formed → `state` equals the one in the cookie
  (login CSRF) → `code` is present → the code is swapped for tokens (the PKCE verifier is sent) →
  the ID token is verified: RS256 signature against Google's keys, `iss`, `aud` (our client id), `exp`,
  `nonce` (ties it to this attempt) and `email_verified` is `true`.
- The user is found by Google's account id (`sub`) and **never by email**. First time: a new user is
  created with a random username `user_` + 8 characters (not derived from the email, which stays private).
- Success: `302 Found` to `APP_BASE_URL` (a fixed address, never taken from the request) with the usual
  `refresh_token` cookie (section 6). **No token is placed in the URL.** The frontend then calls
  `POST /auth/refresh` for an access token.
- Every outcome, success or error, clears the flow cookie: a flow works once.
- Errors:
  - missing, broken or mismatched flow cookie or `state` → `400 invalid_oauth_state` (Google is **not** called)
  - no `code` (e.g. the person pressed Cancel), Google refusing the code, or any ID-token check failing
    → `400 google_login_failed` (the same for every reason; the reason goes to the log only)
  - the Google account's email already belongs to an account here → `409 account_exists`.
    It is **never linked automatically** (decision `docs/decisions/0002-no-automatic-account-linking.md`).
    The person logs in with their password instead.

### 2.18 Export all my notes
`POST /exports` (no body)
- Starts building a zip of the caller's **own** notes (not notes shared with them), one Markdown file
  per note. The zip is built later, by a background worker, so this answers at once.
- Success: `202 Accepted` with a `Location: /exports/{id}` header and
  `{"id", "status": "queued", "created_at", "finished_at": null, "download_url": null}`.
- If an export of yours is already `queued` or `running`, that one is returned (same `id`) instead of
  starting a second. A `failed` or `done` one does not count: asking again starts a new export.

### 2.19 Check an export
`GET /exports/{id}`
- `status` is one of `queued`, `running`, `done`, `failed`. When `done`, `finished_at` is set and
  `download_url` is `/exports/{id}/download`. Poll this until it is `done` or `failed`.
- Someone else's export, or an id that does not exist: `404 export_not_found` (the same answer).

### 2.20 Download an export
`GET /exports/{id}/download`
- `200` with the zip (`Content-Type: application/zip`, file name `notes-export.zip`).
- Not finished yet: `409 export_not_ready` (has `Retry-After: 5`). The worker gave up: `409 export_failed`
  (request a new one). Finished but the file is gone: `410 export_gone` (request a new one).
- Each file is named `<title-as-lowercase-words>-<8 characters of the note id>.md` and contains the
  title, tags, created and updated times, and the body. A user with more than 10 000 notes gets `failed`.

### 2.21 Ask the assistant
`POST /assistant/chat` with `{"message": "..."}` (1 to 2000 characters, not blank)
- `200` with `Content-Type: text/event-stream`: the answer as Server-Sent Events while it is written.
  Each event's `data` is one JSON object, defined in `notes_api/stream_contract.py`. The order is
  `message_start`, then any number of `text_delta` and `tool_call`, then exactly one `message_end` or `error`.
- The status is sent before the model answers, so a failure of the model is an `error` **event**, not a
  status code. A stream that ends with neither ending was cut off.
- Lines starting with `:` are heartbeats, sent after 10 s of silence. Ignore them.
- Closing the connection cancels the model call.
- `503 assistant_unavailable` if no model is configured (`MODEL_URL`).
- Each message is answered on its own: earlier messages are not sent to the model.

## 3. Errors

Every error, including validation errors, has this shape:
```json
{"error": {"code": "<snake_case>", "message": "<human-readable text>", "details": []}}
```
`details` is always present. `validation_error` lists each bad field in it (`{"field": ..., "problem": ...}`); every other error has `"details": []`.

| Status | code | When |
|---|---|---|
| 400 | `invalid_if_match` | `PATCH /notes/{id}` with an `If-Match` header that is not a quoted positive integer |
| 400 | `invalid_oauth_state` | `GET /auth/google/callback` with a missing, broken or non-matching flow cookie or `state` |
| 400 | `google_login_failed` | `GET /auth/google/callback` where the sign-in did not complete (same response for every reason) |
| 400 | `invalid_reset_token` | `POST /auth/password-reset/confirm` with an unknown, used or expired token |
| 401 | `unauthenticated` | a `/notes` request or `POST /auth/logout-all` without a valid access token |
| 401 | `invalid_credentials` | `POST /auth/login` with an unknown email or a wrong password (same response for both) |
| 401 | `invalid_refresh_token` | `POST /auth/refresh` without a usable refresh-token cookie (same response for every reason) |
| 403 | `forbidden` | the caller can read the note but may not do this (e.g. a viewer editing) |
| 404 | `note_not_found` | no note with that id, **or** the caller can't read it (same response) |
| 404 | `user_not_found` | sharing with a username that doesn't exist |
| 404 | `export_not_found` | no export with that id, **or** it belongs to someone else (same response) |
| 404 | `not_found` | the path doesn't exist, or a `/auth/google/...` route when Google sign-in isn't configured |
| 405 | `method_not_allowed` | e.g. `PUT /notes/{id}` |
| 409 | `account_exists` | `GET /auth/google/callback` where the Google account's email already belongs to an account here |
| 409 | `export_not_ready` | `GET /exports/{id}/download` while the export is still `queued` or `running` (has `Retry-After: 5`) |
| 409 | `export_failed` | `GET /exports/{id}/download` for an export the worker gave up on |
| 409 | `username_taken` | `POST /auth/register` with a username that already exists |
| 412 | `precondition_failed` | `PATCH /notes/{id}` where the note changed since the version in `If-Match` (has the current `ETag` header) |
| 410 | `export_gone` | `GET /exports/{id}/download` for a finished export whose file no longer exists |
| 413 | `payload_too_large` | request body over the size limit |
| 415 | `unsupported_media_type` | POST, PUT or PATCH with a Content-Type other than `application/json` |
| 422 | `validation_error` | bad JSON, missing or invalid fields, unknown fields, bad query values |
| 422 | `cannot_share_with_owner` | `PUT /notes/{id}/shares/{username}` naming the note's owner |
| 428 | `precondition_required` | `PATCH /notes/{id}` without an `If-Match` header |
| 429 | `too_many_attempts` | `POST /auth/login` after too many failed logins (has a `Retry-After` header) |
| 429 | `rate_limited` | any logged-in route, after more than 60 requests at once (then 1 per second) from one user (has a `Retry-After` header) |
| 500 | `internal_error` | an unhandled server error (no internal details leaked) |
| 503 | `assistant_unavailable` | `POST /assistant/chat` when `MODEL_URL` is not set |
| 503 | `temporarily_unavailable` | an edit that kept colliding with other simultaneous changes after 3 attempts (has `Retry-After: 1`; nothing was saved) |
| 503 | `temporarily_unavailable` | `POST /auth/login` or `/auth/password-reset/request` while the server can't count attempts (has `Retry-After: 5`) |

## 4. Other rules
- Unknown fields in a request body: **rejected** (422).
- Max request body size: **4 KB (4,096 bytes)**. Larger → `413 payload_too_large`.
  (Why not 300: the *largest valid* note is title 75 + body 300 + 10 tags × 30 characters, plus JSON syntax,
  and non-English characters take up to 4 bytes each in UTF-8. A 300-byte limit would reject valid notes.)
- Content-Type for POST, PUT and PATCH must be `application/json`; anything else → `415 unsupported_media_type`.
- Health: `GET /health/live` (process is up; 200 always) and `GET /health/ready` (Postgres and Redis answer; else
  `503 {"status":"unavailable","failing":["database"|"redis"]}`, names only, never error text). Both are public.
- If the database is unreachable, requests answer `503 temporarily_unavailable` with `Retry-After: 5`.
- Request ids: every response has an `X-Request-ID` header. If the request sent one made only of letters,
  digits, `.`, `_` and `-` (1 to 64 characters), it is echoed back; anything else (or none) is replaced by a
  fresh random id. The id appears in log lines and in the payload of any job the request queues.
- Storage: PostgreSQL (since Week 2 Day 1).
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

### Example 3: a viewer tries to edit
Request (the caller is `priya`; the note's author is `rishab`, who shared it with priya as `viewer`):
```
PATCH /notes/0193a5c3-1d2e-7f4a-8b5c-6d7e8f9a0b1c HTTP/1.1
Content-Type: application/json
Authorization: Bearer <priya's access token>
If-Match: "1"

{"title": "Hacked"}
```
Response:
```
HTTP/1.1 403 Forbidden
Content-Type: application/json

{"error": {"code": "forbidden", "message": "You don't have permission to do this to this note.", "details": []}}
```
Had rishab **not** shared the note with priya, the same request would get `404 note_not_found`
(rule D1): she isn't allowed to learn that the note exists.

## 6. Users

### The User resource
| Field | Type | Set by | Rules |
|---|---|---|---|
| id | UUID string (uuid7) | server | internal. Appears only inside the user's own access token (`sub`). It is **no longer a credential**: knowing it proves nothing. |
| email | string | client | contains exactly one `@` with text on both sides, at most 254 characters. Stored **lowercase**. Unique. Never shown in any response. |
| username | string | client | 3–20 characters: lowercase letters, digits and `_`. Input is lowercased first, so `Rishab` is stored as `rishab`. Unique. Public (shown as note authors). |
| password | string | client | 8–128 characters. Never stored: only its **Argon2id hash** is. A user created by Google sign-in has **no password** and can't use `POST /auth/login` or password reset. |
| social identity | (provider, subject) | Google | which Google account (`sub`) is this user. The lookup key for Google sign-in, **never the email**. Stored in `social_identities`, where one Google account (provider + `sub`) can belong to only one user. |
| role | `user` or `admin` | server | every new account is `user`. Never set from a request body, and **no API route changes it**: an admin is made directly in the database (README, "Making an admin"). A change takes effect on the user's next request. |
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

### Known security limitations (phases 1 to 4)
- An access token can't be revoked: a stolen one works until it expires (at most 15 minutes),
  even after logout or logout-all.
- A thief who uses a stolen refresh token within 30 seconds of the real client gets through (the grace window).
- No absolute session limit: each refresh grants another 14 days, so an active user stays logged in indefinitely.
- Used and revoked refresh-token rows are never deleted yet (a clean-up job comes with background jobs).
- Login throttling lives in the server's memory: counts reset when it restarts, and each server process
  counts on its own. A burst of parallel guesses can overshoot a limit by a few.
- Anyone can **lock a user out** for 15 minutes by failing 5 logins with their email (the price of
  per-email throttling; the usual fix is a CAPTCHA). A password reset doesn't lift the lock.
- Reset links are written to the server log until real email exists: anyone who can read the log can
  reset any password that is requested. Development only.
- A reset request for a real email does a little more work (saving the token) than one for an unknown
  email, so very careful timing could still tell them apart.
- After a password reset, existing **access** tokens keep working until they expire (at most 15 minutes).
- Emails are not verified (no email delivery yet). Two consequences:
  - **Registration still reveals which emails exist**, through the username: register
    `{victim@x, new_name}` (always 202), then `{other@y, new_name}`. A `409` means the first call created
    an account, so the victim's email was free; a `202` means it was already registered.
  - **Email squatting:** anyone can register someone else's unused email, and the real owner then
    can't use it. Both are fixed by not creating a usable account until the email link is clicked
    (with email delivery, Friday).
- Tokens travel in a header in plain text, so they are only safe over HTTPS (this local build uses plain HTTP).
- Users created before accounts existed have no password and can't log in. Their old notes stay
  private to them, so nobody can read those notes any more (an admin can still delete them).
- Usernames can be discovered: `409 username_taken` at register, and `404 user_not_found` when an owner
  shares a note. Accepted: usernames are not secret, emails and notes are.
- Admin moderation needs a note's id from somewhere else (e.g. a user report): admins can't browse notes.
- The audit trail for admin deletes is only an application log line, not a database table.

### Known security limitations (phase 6: sign in with Google)
- **No linking, in either direction.** A Google sign-in whose email already has an account gets `409`
  (accepted; see decision 0002), and a person who started with Google can't add a password later or link
  a second Google account. There is no "unlink" either.
- Registering with an email that a Google-only account holds still answers `202` (decision D7) but creates
  nothing, so it can't be used to take that email over.
- The person's email at Google is read once, at first sign-in. If they change it at Google, nothing
  here follows (the account is tied to `sub`, so this is safe, just stale).
- One sign-in attempt per browser: starting a second in another tab overwrites the flow cookie, and the
  first tab then gets `400 invalid_oauth_state`.
- Google's signing keys are fetched with a blocking call inside a normal (sync) route, with a 10-second timeout.
- The refresh cookie is `Secure`, so over plain `http://localhost` it works only because browsers treat
  localhost as secure. The redirect URI registered with Google must match `GOOGLE_REDIRECT_URI` exactly.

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
