# 0001: Where the client keeps tokens

**Status:** accepted (Week 2 Day 2, phase 2)
**Affects:** the Week 3 React frontend

## Context

After login the client holds two tokens:

- an **access token** (JWT, 15 minutes), sent on every API call as `Authorization: Bearer ...`
- a **refresh token** (random, 14 days, rotated on every use), used only to get a new access token

Wherever a token is kept, something can steal it. The two main threats in a browser:

- **XSS**: an attacker's script runs in our page and reads anything JavaScript can read
  (`localStorage`, `sessionStorage`, variables).
- **CSRF**: another site makes the browser send a request to our API; the browser attaches
  our cookies automatically.

## Decision

| Token | Where | Why |
|---|---|---|
| Access token | **A JavaScript variable in memory** (React state). Never `localStorage` or `sessionStorage`. | Lost on reload, which is fine: it is re-created from the refresh token. Short-lived, so an XSS theft is limited to 15 minutes. |
| Refresh token | **A cookie** set by the server: `HttpOnly; Secure; SameSite=Strict; Path=/auth` | `HttpOnly`: page scripts can't read it, so XSS can't steal it. `Secure`: HTTPS only. `SameSite=Strict`: other sites can't make the browser send it (CSRF). `Path=/auth`: sent only to the auth routes, never with ordinary API calls. |

On page load (or when the access token is about to expire), the frontend calls `POST /auth/refresh`;
the browser sends the cookie by itself, and the response carries a new access token and a new cookie.

## CSRF on the cookie routes

`/auth/refresh` and `/auth/logout` are authenticated by the cookie alone, so CSRF matters there.
Two independent defences:

1. `SameSite=Strict`: the browser doesn't send the cookie on requests started by another site.
2. These routes require `Content-Type: application/json` (the 415 check). A cross-site request
   with that content type triggers a CORS preflight, which this API does not approve.

## Rotation and reuse detection

Each refresh token works once. Using it marks it used and issues a new one in the same **family**
(one family = one login on one device).

- Used again **within 30 seconds**: probably a network retry (the client never received the
  replacement). The earlier replacement is cancelled and a **fresh** token is issued.
  (Correction to the first sequence diagram, which said the *same* replacement is sent again:
  that is impossible, because only the token's hash is stored.)
- Used again **after 30 seconds**: treated as theft. The whole family is revoked, so the thief
  and the real user both have to log in again.

## Consequences

- An XSS bug can still *use* the access token while the page is open; it just can't take the
  refresh token away. XSS must still be prevented (React escapes output by default).
- Logout can't recall an access token already issued: it stays valid for up to 15 minutes.
- Local development over plain HTTP: browsers allow `Secure` cookies on `localhost`.
- Rejected: **both tokens in `localStorage`** (one XSS steals a 14-day session);
  **access token in a cookie too** (every API route would then need CSRF protection).
