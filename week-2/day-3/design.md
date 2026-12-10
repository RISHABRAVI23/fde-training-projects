# Day 3 design: Notes API write paths

Decisions below were filled in by Claude at my request (I was stuck). My own first
guesses are kept on the "My first guess" lines so I can compare and learn from the gaps.
I still need to explain each decision back in my own words (teach-back).

## Options to choose from

- Isolation level: Read Committed | Repeatable Read | Serializable
- Locking approach: none | SELECT ... FOR UPDATE | optimistic (version column + If-Match)
- Retry needed on failure? (serialization failure 40001, deadlock): yes / no

Facts from the Week 1 schema that drive the choices:
- notes.id is a UUID primary key. Collisions are practically impossible, and the PK
  would reject one anyway.
- tags.name is UNIQUE. note_tags links notes to tags, with ON DELETE CASCADE from notes.
- Note edits happen as GET (read) then PUT (write): two requests, so two transactions.

## Write path 1: create a note

- My first guess: Read Committed, none, retry YES/NO, "two notes could have the same id".
- Isolation level: Read Committed
- Locking approach: none
- Retry needed? No, for the note itself. Tags are the exception: insert them with
  INSERT ... ON CONFLICT (name) DO NOTHING, in sorted order, so two creates using the
  same new tag never fail or deadlock.
- Reason: a create has no read-then-decide step. The UUID PK makes id clashes
  practically impossible, and the PK constraint would reject one anyway (error 23505).
  No rule such as a per-user note limit exists, so there is no write skew risk.
- What could go wrong if I choose wrongly? Raising the level adds retries for nothing.
  Inserting tags with a plain INSERT would make two creates with the same new tag fail
  with a unique violation.

## Write path 2: edit a note (two people edit at once)

- My first guess: Repeatable Read + FOR UPDATE, retry yes. This does not work: a lock
  cannot span the GET and the later PUT (they are separate transactions, with human
  thinking time between them), and FOR UPDATE under Repeatable Read raises 40001 after
  waiting if the row changed.
- Isolation level: Read Committed
- Locking approach (as BUILT): optimistic version column (integer, starts at 1, sent as the
  ETag) PLUS a short SELECT ... FOR UPDATE inside the PATCH request: lock the row, compare
  its version with If-Match, then 412 or write and version += 1.
  (My first draft planned one conditional UPDATE ... WHERE version = :v. Same idea; I chose
  lock-then-compare because the code already did FOR UPDATE and it tells 404 from 412 easily.)
- Retry needed? The CLIENT retries after a 412: re-read, re-apply, send the new ETag. The
  server never silently retries with the old data. The SERVER retries only deadlocks (40P01)
  and serialization failures (40001), up to 3 times, logged, from scratch (including the
  version check, so a retry can turn into a 412). After 3 -> 503 + Retry-After.
- Reason: the stale read happens across requests (GET, then PATCH), so no database lock can
  cover it: only the version check detects it. The FOR UPDATE is still useful, but only for
  the short compare-and-write inside ONE request: it stops two simultaneous PATCHes that both
  carry the current version from both passing the check. (My earlier claim that a lock is
  useless on this path was too strong.)
- What could go wrong if I choose wrongly? Last write wins silently (lost update), or
  rows stay locked for as long as a person thinks.
- HTTP behaviour: stale version -> 412 Precondition Failed, missing If-Match header ->
  428 Precondition Required. If the id does not exist at all -> 404 (check this when the
  UPDATE returns zero rows, to tell 404 from 412).
- If an edit also changes tags: do it in the same transaction, lock the note row first
  (the UPDATE does that), then touch tags in sorted order.

## Write path 3: delete a note

- Isolation level: Read Committed
- Locking approach: none
- Retry needed? No
- Reason: DELETE ... WHERE id = :id is a single atomic statement, and it takes the row
  lock itself. note_tags rows go away through ON DELETE CASCADE. Deleting twice is harmless
  (the second returns 404). A concurrent edit that loses the race updates zero rows and
  gets 404.
- What could go wrong if I choose wrongly? Extra locking or a higher level adds retries
  without protecting anything. (Possible later extension: require If-Match on delete so
  someone cannot delete a note they have not seen the latest version of.)

## Write path 4: write an audit log entry

- Isolation level: Read Committed
- Locking approach: none
- Retry needed? No extra retry. If the surrounding transaction is retried, the audit
  insert is simply redone with it.
- Reason: it is an append-only INSERT, with no read-then-decide and no unique key to
  fight over.
- Should the audit row be written in the same transaction as the note change? Why?
  Yes. Same transaction means both happen or neither does: no change without an audit
  entry, and no audit entry for a change that rolled back. Written by the application
  (not a trigger), because only the application knows who the actor is.

## Search (full-text)

- Generated column expression (which columns, which language config):
  search_vec tsvector GENERATED ALWAYS AS (
    setweight(to_tsvector('english', coalesce(title, '')), 'A') ||
    setweight(to_tsvector('english', coalesce(body, '')), 'B')
  ) STORED
  (title matters more than body; the two-argument to_tsvector with a fixed config is
  allowed in a generated column.)
- Index type: GIN on search_vec
- Ranking function and highlight function: ts_rank for ordering, ts_headline on body for
  the snippet (bodies are at most 300 characters, so this is cheap).
- Query function for user input, and why: websearch_to_tsquery('english', :q), because
  it accepts raw user input (quotes, minus) and does not raise syntax errors. Same
  'english' config as the stored vector.

## Audit log partitioning

- Partition type and key: range, by created_at, one partition per month.
- Primary key (must include the partition key?): yes: (id, created_at). Also an index on
  (note_id, created_at) for "history of this note" queries.
- How future partitions get created (as BUILT): the migration creates this month and the next 3
  and a DEFAULT partition (so a missed run never makes a note edit fail);
  `python -m notes_api.audit_log [--months-ahead N]` creates more and is safe to repeat. Nothing
  runs it automatically yet: it must run at least once a month.
- Retention idea (DESIGN ONLY today, implement Friday):
  - Policy: keep N months of audit history (N is a business/legal decision; start with 12).
  - Job: once a month, after ensure_audit_partitions, find partitions whose whole range is older
    than N months and drop them: `ALTER TABLE audit_log DETACH PARTITION audit_log_YYYY_MM`
    followed by `DROP TABLE audit_log_YYYY_MM` (DETACH ... CONCURRENTLY if writers must not be
    blocked). Dropping a month is nearly instant and creates no dead tuples, unlike DELETE
    of millions of rows (slow, bloats the table, needs VACUUM).
  - Never touch the current month, the future ones, or audit_log_default.
  - Safety: log what was dropped; dry-run mode that only prints; refuse to drop if fewer than
    N months would remain; check audit_log_default is empty (rows there mean a missed partition
    job and need fixing first, not deleting).
  - Open: archive a month to cold storage (pg_dump of that partition) before dropping it?

## Multi-row writes: lock ordering

- If any path touches more than one row, in what order do I lock them? Note row first,
  then tags in ascending name order (and tag ids ascending if locking by id).
- Why does that order prevent deadlocks? Every transaction acquires locks in the same
  global order, so no two transactions can each hold something the other is waiting
  for: no cycle, no deadlock.

## Open questions

- Is ETag = version integer (my plan) better than using updated_at? (Timestamps can
  collide or lose precision, so I lean to a version integer.)
- Do I want If-Match on DELETE too?
- ANSWERED: the audit log records WHICH fields changed, never their values (my choice,
  following the existing "ids only, never the note's content" rule).

## Changes after building (what I got wrong and why)

- Delete (path 3): NOT a single bare DELETE as designed. It now locks the row first
  (SELECT ... FOR UPDATE), then deletes and writes the audit row, so two simultaneous deletes
  of one note produce exactly one audit entry (the second sees "gone").
- Search: the snippet is built from title + body together, with « » markers instead of HTML
  tags (ts_headline does not escape HTML, so <b> tags around raw note text would be an XSS
  risk). A blank q means "no search". Search matches whole words, not fragments.
- Audit log: records field NAMES only. The monthly partitions are created by
  `python -m notes_api.audit_log`, not by the models; Alembic ignores them via
  `include_in_migrations`. Audit rows have their own id factory, so tests that script note ids
  are not disturbed.
- Gotcha learned: a DEFAULT partition is a safety net, but Postgres refuses to create a month's
  partition while the default one still holds rows from that month.
