# Threat model: Notes API accounts and permissions

**Author:** Rishab Ravi (drafted with Claude in builder mode)
**Date:** 2026-12-08

## 1. Scope

- **In scope:** the accounts and permissions part of the Notes API. Registration and login (Argon2id), short-lived access tokens, rotating refresh tokens with reuse detection, logout and "revoke all sessions", user and admin roles, note sharing (owner / editor / viewer), password reset, account enumeration, and signing in with Google using the authorization code flow with PKCE.
- **Out of scope:**
  - **React frontend** (XSS in the browser, UI token handling): doesn't exist until Week 3. Only the *decision* on where tokens live is made today, in a separate decision record.
  - **Email delivery** (interception, spoofing): reset links are written to the log today; emailing them is Friday's job.
  - **OAuth provider compromised** (e.g. Google hacked): we trust Google's signing keys; nothing we can do. Accepted.
  - **Compromised server** (attacker runs code on it): they'd have the signing key too. Hashing limits what they get from the database; full defence is out of scope.
  - **Denial of service and infrastructure** (flooding, TLS, network): handled at deployment. HTTPS is assumed everywhere. Login throttling *is* in scope.
  - **Dependency vulnerabilities**: handled by `pip-audit` in CI. Checking an auth library's advisories before adopting it *is* in scope.

## 2. What we protect (assets)

| Asset | Why it matters |
|---|---|
| Note contents | The main thing users trust us with; may be private. |
| Password hashes | If leaked, attackers crack weak passwords offline and try them on other sites. |
| Whether an email has an account | Lets attackers build a target list for password guessing and phishing (enumeration). |
| Email addresses | Personal data; leaking them is a privacy breach. |
| Refresh tokens | Long-lived; a stolen one keeps an attacker logged in for days. |
| Password reset tokens | Whoever holds a valid one can take over the account. |
| JWT signing key | Forges a valid access token for **any** user, admin included. |
| OAuth `client_secret` | Lets someone pretend to be our app to Google. (Not the PKCE verifier, which is a one-off value per login.) |
| Roles and shares | Changing them silently grants access: e.g. making yourself admin or editor. |

## 3. Who might attack (attackers)

| Attacker | Starting access | Goal |
|---|---|---|
| Anonymous internet user | No account. Can reach the public routes: register, login, refresh, reset request/complete, OAuth start/callback. | Find which emails have accounts, guess passwords, forge a token. |
| Logged-in user | A real account and a valid access token. | Read or change notes not shared with them, edit a note they can only view, make themselves admin. |
| Thief with a stolen token | An access token (works ≤ 15 min) or a refresh token (works until used or expired). | Stay logged in as the victim and read or change their notes. |
| Malicious website | The victim visits their site or clicks their link while logged in to ours. | Steal an OAuth code, link the victim's account to the attacker's Google login (CSRF on the callback). |
| Insider / leaked backup | Can read the database or logs, can't run code on the server. | Use stored tokens, reset links or password hashes to log in as users. |

## 4. Entry points

**Public (no token):**
- `POST /auth/register`
- `POST /auth/login`
- `POST /auth/refresh` (refresh token in a cookie)
- `POST /auth/password-reset/request`, `POST /auth/password-reset/complete`
- `GET /auth/google/start`, `GET /auth/google/callback` (Google redirects the browser here with `code` and `state`)

**Protected (access token in the `Authorization: Bearer` header):**
- `POST /auth/logout`, `POST /auth/logout-all`
- `POST /notes`, `GET /notes`, `GET /notes/{note_id}`, `PATCH /notes/{note_id}`, `DELETE /notes/{note_id}`
- `PUT /notes/{note_id}/shares/{username}`, `DELETE /notes/{note_id}/shares/{username}` (owner only)
- Admin-only routes, if any (e.g. changing a user's role)

**Inputs besides the JSON body:** path parameters (`note_id`, `username`), query parameters (`GET /notes` filters), the `Authorization` header, the refresh-token cookie.

**Indirect:** the reset link a user clicks; Google's call back to us; the application log (reset links are written there today, so anyone who can read logs can reset passwords).

## 5. Threats, defences and the test that proves each one

| # | Threat | Attacker | Defence | Test that proves it |
|---|---|---|---|---|
| 1 | Reads another user's note by changing the id in `GET /notes/{id}` (IDOR) | Logged-in user | Ownership / share check in the **service layer**, deny by default | User B `GET`s user A's unshared note → 404 (D1). **Tested, phase 3** (`test_api_sharing.py`) |
| 2 | A viewer edits or deletes a shared note | Logged-in user | `can_edit` / `can_delete` in the service layer | Viewer `PATCH` → 403; editor `PATCH` → 200; editor `DELETE` → 403. **Tested, phase 3** |
| 3 | A new route is added later without an auth check | Any | Each protected route declares `current_user`; a test that walks **every** route makes forgetting it impossible to miss (phase 5: auth is per-route, not on the router as first planned) | Test walks **every** route in the app: each non-public route returns 401 with no token. **Tested, phase 5** (`test_every_route.py`: also 404 to strangers on every note route, and fails on any unclassified route) |
| 4 | Guesses passwords (brute force, credential stuffing) | Anonymous | Argon2id (slow), throttling per account and per IP, length-based password policy | 6th failed login in a window → 429; a 7-character password at register → 422. **Tested, phase 4** (`test_api_throttle.py`) |
| 5 | Finds out which emails have accounts | Anonymous | Same response and similar timing for "no such email" and "wrong password"; same reset response either way; signup decision D7 | Login with unknown email vs wrong password → identical status and body; reset request for unknown email → same 202; unknown emails are throttled like real ones. **Tested, phases 1 and 4** |
| 6 | Database leak exposes passwords and tokens | Insider | Argon2id hashes; refresh and reset tokens stored as SHA-256 hashes only | After register, the stored value starts `$argon2id$`; no raw refresh/reset token appears in any table. **Tested, phases 1, 2 and 4** |
| 7 | Forged or tampered access token | Anonymous | Server pins `HS256`; verify signature **first**, then `exp`, `iss`, `aud` | Requests with a tampered payload, `alg: none`, wrong `aud`, and expired token → all 401. **Tested, phase 1** (`test_api_auth.py`) |
| 8 | Stolen refresh token used by a thief | Thief | Rotation on every refresh; reuse of a used token outside the grace window revokes the whole family (D3, D4) | Refresh with R1 → R2; refresh with R1 again after the grace window → 401, and R2 now also → 401. **Tested, phase 2** (`test_api_refresh.py`) |
| 9 | Stays logged in after the victim logs out or resets password | Thief | Logout revokes the family; logout-all and password reset revoke every refresh token of the user | After logout-all, and after a password reset, every earlier refresh token → 401. **Tested, phases 2 and 4** |
| 10 | Reset token guessed, reused or used late | Anonymous / Insider | `secrets.token_urlsafe(32)`, stored hashed, single-use, expires (D6) | Using a reset token twice → second fails; using one after expiry → fails. **Tested, phase 4** (`test_api_reset.py`) |
| 11 | OAuth code stolen or callback CSRF | Malicious website | `state` checked on callback; PKCE verifier; redirect URI registered exactly with Google; ID token checked for `iss`, `aud`, `exp` | Callback with a wrong or missing `state` → 400; ID token with wrong `aud` → rejected. **Tested, phase 6** (`test_api_google.py`, `test_google.py`): wrong, missing or broken state/cookie → 400 and Google is never called; bad `iss`, `aud`, `exp`, `nonce`, signature, `alg: none`, key confusion and unverified email → rejected; the PKCE verifier from the cookie reaches Google; redirects are never followed; flow cookie is `HttpOnly; Secure; SameSite=Lax`, one use. Checked by planting 17 bugs in a copy: all caught (one gap, redirects, found and closed) |
| 15 | Takes over an account by registering someone's email first, then waiting for them to sign in with Google (pre-account takeover) | Anonymous | Google users are found by `sub`, never by email; an email that already has an account is refused, never linked (decision 0002) | Google sign-in with a password account's email → 409, nothing linked, the password account still works. **Tested, phase 6** (`test_email_of_a_password_account_is_refused_not_linked`) |
| 12 | Makes themselves admin | Logged-in user | Role is never taken from a request body, and **no API route changes roles** (phase 3 decision): admins are made in the database | Register with `"role": "admin"` → 422; no request body in the OpenAPI schema has a user `role` field. **Tested, phase 3** (`test_api_sharing.py`) |
| 13 | Secrets committed to git | Insider / anyone with the repo | Secrets from environment only, fail at startup if missing; secret scan in pre-commit and CI | `gitleaks` over the full git history reports nothing; app fails to start without `JWT_SECRET`. **Tested, phase 5**: full-history scan clean, gitleaks in pre-commit and in CI (`SECURITY_FINDINGS.md`); startup test since phase 1 |
| 14 | Tokens or passwords written to logs | Insider | Never log request bodies or tokens; only ids | Log a full login + refresh; assert the password and tokens don't appear in captured logs (except the dev-only reset link, accepted below). **Tested, phase 4**: login, refresh and reset, every logger captured |

**Status after phase 6 (2026-12-09):** rows 1–15 are tested, **against a fake Google**: no sign-in with
real Google credentials has been run yet. Open findings and accepted risks from the phase 5 review:
`SECURITY_FINDINGS.md`. Phase 6 limitations: `CONTRACT.md`, "Known security limitations (phase 6)".

## 6. Decisions this forces

> Claude's recommendations. Confirm or change each one.

| # | Question | Decision | Why |
|---|---|---|---|
| D1 | Another user's note: 403 or 404? | **404** if you can't see the note at all; **403** if you can see it but not do this action (e.g. viewer editing) | 404 doesn't reveal that a note exists. Changes the current contract, where any user can read any note. |
| D2 | Access token lifetime? | **15 minutes** | Limits a stolen token's use; refresh keeps users logged in. |
| D3 | Refresh token lifetime, and the reuse grace window? | **14 days**, **30-second** grace window | Grace window stops network retries from logging users out. |
| D4 | On refresh-token reuse: revoke the family or all sessions? | **The family** | Reuse proves one chain leaked, not the whole account. Logout-all and password reset revoke everything. |
| D5 | What can an admin do with other users' notes? | **Delete (moderate), not read or edit**. **Confirmed by Rishab, 2026-12-08** | Balances content control with privacy, as you argued earlier. Admin actions are logged. Phase 3 changes `can_edit` to match. |
| D6 | Reset token lifetime? Sessions after a reset? | **30 minutes**, single-use; reset **revokes all sessions** | The user may be resetting because someone else got in. |
| D7 | Signup with an existing email: what response? | **Same 202 "check your email" either way**; the real account email arrives only for new signups | Closes the enumeration hole `/owasp-check` found in the url-shortener. Costs a little usability. |

## 7. Not covered / accepted risks

- **Reset links in the log** until Friday: anyone with log access can reset a password. Accepted for development only.
- **Login lockout as a weapon** (phase 4): anyone can block a user's logins for 15 minutes by failing 5 times
  with their email. Accepted; a CAPTCHA would be the usual fix. Throttle counts live in memory (lost on restart).
- **30-second refresh grace window:** a thief who replays within it gets through.
- **Access tokens can't be revoked:** a stolen one works for up to 15 minutes after logout.
- **Hooks don't catch edits made through Bash:** the `.env` protection is a safety net, not a wall.
- **Registration still reveals which emails exist (row 5 only partly closed).** Found after phase 1:
  the username `409` is a second channel. Register `{victim@x, new_name}`, then `{other@y, new_name}`:
  `409` means the victim's email was free, `202` means it was registered. It also allows **email
  squatting**. A flaw in Claude's recommended design (D7 plus a 409 on usernames). Fix: don't create a
  usable account until the email link is clicked (Friday). Tracked by an `xfail` test.
- **Admins moderate blind** (D5, phase 3): they can't browse or read notes, so they need a note's id
  from somewhere else (e.g. a user report). Admin deletes are audited in the application log only, not
  in a database table.
- **Notes of pre-account users** became unreadable to everyone in phase 3 (their authors can't log in).
- **Social login** may move to Saturday if the day runs long (allowed by the guide); its rows (11) stay in this model.
