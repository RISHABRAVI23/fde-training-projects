# Notes API: contract

Version: v1    Base URL: http://127.0.0.1:8000

**Access model:** notes are **public**: anyone can read them, with no identity needed. Only the note's
**author** can edit or delete it. Writes identify the user with a secret user ID in the `X-User-Id` header (section 6).

## 1. The Note resource

| Field | Type | Set by | Required on create? | Rules / limits |
|---|---|---|---|---|
| id | UUID string (uuid7) | server | n/a | uuid7: same size as uuid4, but starts with a timestamp, so sorting by id = sorting by creation time |
| author | string (a username) | server, from the `X-User-Id` header of the request that created the note | n/a (sending it in the body → 422, as an unknown field) | never changes. The author's **user ID is never shown** in any note response. |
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

| Endpoint | Needs `X-User-Id`? |
|---|---|
| `POST /users` | no |
| `GET /notes`, `GET /notes/{id}` | no (public) |
| `POST /notes` | yes |
| `PATCH /notes/{id}`, `DELETE /notes/{id}` | yes, and it must be the note's author |

**Order of checks** for requests that need the header (the first failing check decides the response):
413 / 415 → `401 unauthenticated` → `422 validation_error` → `404 note_not_found` → `403 not_author`.

### 2.1 Create a note
`POST /notes`
- Header: `X-User-Id` (required).
- Request body: `title` (required), `body`, `tags`. Any other field is rejected (section 4).
- Success: `201 Created`, header `Location: /notes/<id>`, body: the full note, with `author` = the caller's username.
- Errors:
  - `X-User-Id` missing, not a valid UUID, or not a known user → `401 unauthenticated`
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
- Header: `X-User-Id` (required), and it must belong to the note's author.
- Request body: any of `title`, `body`, `tags`. Every field is optional. Fields that are left out are unchanged. Same rules as on create.
- `tags`, when sent, **replaces** the whole list (`[]` clears it).
- `updated_at` is set to the current time; `created_at` never changes.
- Success: `200 OK`, body: the updated note.
- Errors:
  - `401 unauthenticated` (header missing, invalid or unknown)
  - `403 not_author` (the note exists, but the caller isn't its author)
  - `404 note_not_found`
  - `422 validation_error`
  - empty body `{}` is **not** an error: `200 OK` with the unchanged note, and `updated_at` stays the same.
    (The same applies when every field sent equals its current value.)

### 2.5 Delete a note
`DELETE /notes/{id}`
- Header: `X-User-Id` (required), and it must belong to the note's author.
- Success: `204 No Content`, no body.
- Errors: `401 unauthenticated`, `403 not_author`, `404 note_not_found`, `422 validation_error` (bad id).
- Deleting the same note again: `404 note_not_found`.

### 2.6 Create a user
`POST /users`
- No header needed.
- Request body: `{"username": "..."}`. Any other field is rejected.
- Success: `201 Created`, body:
  ```json
  {"id": "0193a5c2-7b1e-7c3d-9f20-4e8a6b1c2d3f", "username": "rishab", "created_at": "2026-11-28T10:00:00Z"}
  ```
  **This is the only time the user ID is ever returned.** The client must store it: it is the user's secret.
  No `Location` header, because there is no endpoint for reading a user.
- Errors:
  - username taken (compared case-insensitively) → `409 username_taken`
  - invalid username, missing field, unknown field, malformed JSON → `422 validation_error`
  - `413` / `415`, as for notes

## 3. Errors

Every error, including validation errors, has this shape:
```json
{"error": {"code": "<snake_case>", "message": "<human-readable text>", "details": []}}
```
`details` is always present. `validation_error` lists each bad field in it (`{"field": ..., "problem": ...}`); every other error has `"details": []`.

| Status | code | When |
|---|---|---|
| 401 | `unauthenticated` | a write without a valid, known `X-User-Id` |
| 403 | `not_author` | PATCH or DELETE on someone else's note |
| 404 | `note_not_found` | no note with that id |
| 404 | `not_found` | the path doesn't exist |
| 405 | `method_not_allowed` | e.g. `PUT /notes/{id}` |
| 413 | `payload_too_large` | request body over the size limit |
| 409 | `username_taken` | `POST /users` with a username that already exists |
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
X-User-Id: 0193a5c2-7b1e-7c3d-9f20-4e8a6b1c2d3f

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
X-User-Id: 0193a5c2-7b1e-7c3d-9f20-4e8a6b1c2d3f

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
X-User-Id: 0193a5c4-2e3f-7a5b-9c6d-7e8f9a0b1c2d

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
| id | UUID string (uuid7) | server | **secret**: returned once by `POST /users`, never shown anywhere else |
| username | string | client | 3–20 characters: lowercase letters, digits and `_`. Input is lowercased first, so `Rishab` is stored as `rishab`. Unique. |
| created_at | ISO 8601 UTC datetime string | server | |

### How identification works
- Every write (`POST /notes`, `PATCH`, `DELETE`) sends `X-User-Id: <the user's id>`.
- The server looks up the user. Missing header, a value that isn't a UUID, or an unknown ID → `401 unauthenticated`.
- The user ID works like an **API key**: knowing it proves who you are. It must stay secret, which is
  why notes show the **username** and never the ID, and why there is no endpoint that lists users.

### Not supported (deliberately)
- Renaming or deleting a user, or listing users. Authors therefore never change, and notes are never orphaned.

### Known security limitations
- **No passwords.** Anyone who learns a user's ID can act as that user.
- An ID can't be rotated or revoked. A lost ID means that user's notes can never be edited again.
- The ID travels in a header in plain text, so it is only safe over HTTPS (this local build uses plain HTTP).
- Real authentication (passwords, login, expiring tokens) is out of scope for this build.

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
