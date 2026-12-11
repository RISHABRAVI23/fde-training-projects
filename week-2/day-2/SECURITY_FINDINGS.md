# Security findings: Notes API (Week 2 Day 2, phase 5)

Findings from the phase 5 checks of the accounts and permissions work (phases 1–4).
Every entry is tagged `security`. Status is one of: **open** (needs a decision or a fix),
**accepted** (a known risk we chose to live with, see THREAT_MODEL.md section 7), **fixed**,
or **false positive**.

## How the checks were run (2026-12-09)

| Check | What | Result |
|---|---|---|
| Route walk | `tests/test_every_route.py`: every route must be classified public or protected; every protected route without a token → 401; every `{note_id}` route called by a stranger → 404 and nothing changes | 17 tests pass. 4 planted bugs (unclassified route, missing login, missing permission check, route hidden from the docs) were each caught |
| Secret scan, projects repo | `gitleaks git` 8.30.1 over the **full history** (33 commits; merge commits add no content of their own) | **No leaks.** Scanner proven to work first: it caught a planted fake GitHub token and a planted random `JWT_SECRET` |
| Secret scan, training repo | the same, over `FDE Training` (7 commits) | 6 findings, all **false positives** (S1) |
| OWASP review | `/owasp-check` over `week-1/day-5/notes-api/notes_api` (16 files) | 5 confirmed findings (O1–O5), 1 suspected outside the checklist (O6) |

## Findings

| ID | Tag | Severity | Where | Finding | Status | Next step |
|---|---|---|---|---|---|---|
| O1 | `security` | medium | `notes_api/routers/auth.py:100-104` | **Registration reveals which emails exist**, through the username `409`: register `{victim@x, fresh_name}` then `{other@y, fresh_name}`; `409` means the first created an account (so the email was free). Also allows **email squatting**. | open (known since phase 1; `xfail` test in `test_api_auth.py`) | Friday: don't create a usable account until the emailed link is clicked; then register can answer `202` for everything and the `xfail` test should pass |
| O2 | `security` | low | `notes_api/services.py:167-179` | Reset request for a **real** email does more work (insert, commit, send) than for an unknown one (one `SELECT`). Same response, but careful timing could tell them apart. | accepted | Friday: send emails from a background job, so both paths do the same work in the request |
| O3 | `security` | low | `notes_api/db.py:34`, `notes_api/db.py:39` | `os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)` falls back to a **hard-coded URL with a password** (`app_dev_password`). A deployment that forgets `DATABASE_URL` silently uses it instead of failing. Same pattern as the url-shortener finding. | **fixed** (2026-12-09, owner's decision) | `DATABASE_URL` is now required: `database_url()` raises, and the app checks it at startup like `JWT_SECRET`. Tests: `test_database_url_has_no_built_in_default`, `test_app_refuses_to_start_without_database_url` (both failed before the fix). README shows the local value to set. The url-shortener still has the same pattern (its own pending finding) |
| O4 | `security` | low | `notes_api/mailer.py:24-25` | The dev mailer **logs live reset links**: anyone who can read the log can take over an account that requested a reset. | accepted (dev only; THREAT_MODEL section 7) | Friday: real email delivery; never log the link |
| O5 | `security` | low | `notes_api/services.py:197`, `notes_api/security.py:129-136` | Access tokens can't be revoked: after a password reset or logout, a stolen one still works for **up to 15 minutes**. | accepted (CONTRACT "Known security limitations") | If that's too long: shorter lifetime, or a per-user "tokens valid after" time checked in `user_for_token` |
| O6 | `security` | low | `notes_api/deps.py:155-157`, `notes_api/main.py` (middleware) | **Suspected.** The 4 KB body limit is checked from the `Content-Length` header; a **chunked** request has none, so `await request.body()` reads it all into memory before the size check rejects it. A memory-exhaustion risk if nothing in front of the app limits body size. | open (suspected) | Confirm against a real server (send a large chunked body, watch memory) or the proxy's body limit. Fix: read the body in pieces and stop after 4 KB. Not provable with `TestClient`, which reads the whole body before the app sees it |
| S1 | `security` | none | training repo, `graphify-out/projects/graphify-out/cache/stat-index.json` (commit `dcf62ab`) | gitleaks `generic-api-key` ×6. Checked: every value is a 64-character **SHA-256 file fingerprint** graphify uses to notice changed files, flagged because the file names next to them contain "api" or "password". | false positive, **resolved** (2026-12-09) | Training repo: `.gitignore` now excludes every graphify `cache/` folder (124 files untracked, still on disk), and `.gitleaks.toml` allowlists only `graphify-out/**/cache/stat-index.json`. Full-history scan now clean; a planted secret in another cache file and in ordinary code is still caught |

## What changed to keep these from coming back

- `tests/test_every_route.py` runs in CI: a new route must be classified, and is then checked for 401 and for 404 to strangers.
- `.pre-commit-config.yaml`: the gitleaks hook blocks a commit that contains a secret (proven with a staged fake secret).
- `.github/workflows/ci.yml`: a `secrets` job scans the **full** history on every pull request, with a pinned gitleaks version whose download is checked against its published SHA-256.

## Not checked here

- Dependency vulnerabilities (a different tool: `pip-audit`).
- Social login (phase 6): checked in phase 6, see threat-model rows 11 and 15. Not part of this phase 5 review.
