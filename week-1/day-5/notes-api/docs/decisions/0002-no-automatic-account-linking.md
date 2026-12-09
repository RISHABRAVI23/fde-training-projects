# 0002: Never link a Google account to a password account by email

**Status:** accepted (Week 2 Day 2, phase 6)
**Affects:** `POST /auth/register`, `GET /auth/google/callback`, the `social_identities` table

## Context

Someone signs in with Google, and Google says their email is `a@x.com`. An account with that
email may already exist here, made with a password. Linking them automatically looks friendly:
"you're the same person". But our accounts are **not email-verified** (no email delivery yet).

## The attack this is about (pre-account takeover)

1. The attacker registers `victim@x.com` with a password they choose. We never check that they own it.
2. Later the real owner signs in with Google as `victim@x.com`.
3. If we linked by email, the real owner would land in the account whose password the attacker knows.

## Decision

- A Google user is found by **Google's permanent account id** (`sub`), never by email.
- If the email already belongs to an account here: **refuse** with `409 account_exists`, link nothing,
  create nothing. The person logs in with their password.
- A Google-only user has no password. Password reset sends nothing for them, and registering with
  their email still answers `202` (the usual no-leak answer, decision D7) but creates nothing.

## Trade-offs

- A person with a password account can't use Google with the same email until a "link while logged in"
  feature exists. That feature is safe because the person has already proved they own the account.
- `409 account_exists` tells the caller that an account with that email exists, but only after
  they have signed in at Google *as* that email, so they already own it. Nothing is revealed to anyone else.
- Revisit when emails are verified: linking after a verified email is then acceptable.
