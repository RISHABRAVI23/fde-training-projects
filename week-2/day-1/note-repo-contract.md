# NoteRepo contract

The promises every `NoteRepo` implementation must keep (in-memory and Postgres).

- Write plain English, one promise per bullet. No code.
- Each bullet should be something a test could check.
- Put `?` in front of anything you are unsure about.
- First pass: work from the `NoteRepo` Protocol and your own reasoning.
  Only then compare with the docstrings and `test_store.py`.

## create

`create(*, author, title, body, tags) -> Note`

- Normal case:
  - The returned `Note` has the given author, title, body and tags.
- Fields the repo fills in itself:
  - Two notes created one after the other have different `id`s.
  - On a new note, `created_at` equals `updated_at`.
- Edge values:
  - `tags=[]` gives a note whose `tags` is an empty tuple.
  - `tags=["b", "a"]` comes back as `("b", "a")`: the caller's order is kept.
  - Precondition: the caller passes tags that are already lowercase and unique
    (`schemas.py` does this). Duplicate tags are not covered by this contract.
  - Precondition: `author` is the username of an existing user.
  - `tags` may be any iterable, including a generator that can be read only once.
- Side effects:
  - After `create`, `get(note.id)` returns a note equal to the returned one.

## get

`get(note_id) -> Note | None`

- Normal case:
  - After `create`, `get(note.id)` returns a note equal to the created one.
  - With several notes stored, `get` returns the one with the requested `id`.
  - Calling `get` changes nothing: two calls in a row return equal notes.
- Missing id:
  - An `id` that was never created returns `None` and does not raise.

## update

`update(note_id, *, expected_version, title=None, body=None, tags=None) -> Note`

- Normal case:
  - Updating `title`, `body` or `tags` returns a `Note` with the new value.
  - After `update`, `get(note_id)` returns a note equal to the returned one.
- Missing id:
  - Raises `KeyError`, and no note is created.
  - The id is checked before the version: a missing note raises `KeyError`, never `VersionConflictError`.
- Versions (added in Week 2, Day 3):
  - A new note has `version == 1`.
  - Every update that really changes something raises `version` by exactly 1.
  - An update that changes nothing leaves `version` (and `updated_at`) as they were.
  - If `expected_version` is not the stored version, `update` raises `VersionConflictError`
    (`expected` and `current` say which versions) and changes nothing. This is checked
    first: it applies even when no field would change.
  - Postgres only: a deadlock or serialization failure is retried up to 3 times; after that it
    raises `RetriesExhaustedError` and changes nothing. The in-memory repo cannot collide.
- What `None` means:
  - "Not sent": that field keeps its old value.
- Edge values:
  - `body=""` is a real value and empties the body.
  - `tags=[]` removes all tags.
  - A call with no fields returns the note unchanged, including `updated_at`.
  - Sending values equal to the current ones also changes nothing.
  - The same tags in a different order count as a change.
  - `tags` may be any iterable, including a generator that can be read only once.
  - Precondition: new tags are already lowercase and unique.
- Fields that change:
  - Only the fields whose value really differs.
  - `updated_at` is set from the repo's clock when at least one value changes.
- Fields that must stay the same:
  - `id`, `author` and `created_at` never change.
  - Fields that were not sent.
  - All other notes.

## delete

`delete(note_id) -> bool`

- Normal case:
  - Deleting an existing note returns `True`.
- Missing id:
  - An `id` that was never created returns `False` and does not raise.
  - Deleting the same note a second time returns `False`.
- Side effects:
  - After `delete`, `get(note_id)` returns `None`.
  - After `delete`, `list` no longer includes the note, and the total is one lower.
  - Other notes are unchanged, including notes that share a tag with the deleted one.

## list

`list(*, q=None, tags=(), author=None, offset=0, limit=20) -> tuple[list[Note], int]`

- What the two returned values are:
  - The requested page of notes, and the total number of notes matching the filters.
  - The total ignores `offset` and `limit`.
- No filters:
  - Every note matches.
- `author` filter:
  - Matches the whole username, ignoring case.
  - An unknown author gives `([], 0)`.
- `q` filter:
  - Matches notes whose title or body contains `q`, ignoring case.
  - `%`, `_` and backslash are ordinary characters.
  - Not covered by this contract: ignoring case for non-English letters.
- `tags` filter:
  - A note matches if it has at least one of the requested tags.
  - Requested tags are compared ignoring case, and duplicates count once.
  - A tag that no note has gives `([], 0)`.
- Combined filters:
  - A note must satisfy every filter that was given.
- Ordering:
  - Without `tags`: newest `created_at` first, then higher `id` first.
  - With `tags`: most matching tags first, then newest, then higher `id`.
- `offset` / `limit`:
  - Precondition: `offset >= 0` and `1 <= limit <= 100` (the route validates this).
  - Skips `offset` matches, then returns at most `limit` notes, after ordering.
  - An `offset` past the end gives an empty page with the correct total.
- Empty results:
  - An empty repo gives `([], 0)`.

## After comparing with the existing code and tests

Claude filled in this file (builder mode), so there was no separate first pass.

### Promises I missed
- Not applicable, for the reason above.

### Promises that had no test before the contract suite

Now covered by `tests/test_note_repo_contract.py`.

- create: two notes get different ids.
- create: `tags=[]`.
- create: tag order is kept (tested for Postgres only).
- create and update: `tags` as a generator.
- get: a never-created note id returns `None`.
- get: returns the requested note when several exist; calling it changes nothing.
- delete: a never-created id returns `False`.
- delete: `list` and the total drop the note; other notes are unchanged.
- update: changing only `body`; `body=""`.
- update: a reordering of tags moves `updated_at`.
- update: `get` afterwards returns the new note; other notes are unchanged.
- update: a missing id creates nothing.
- list: `%` and `_` are literal (tested for Postgres only); backslash is untested.
- list: a tag that no note has.

### Places where the two stores might differ
- Confirmed by running: in-memory `update` given a generator for `tags` stores `()`,
  because it read the generator twice. This broke the contract; now fixed in `store.py`.
- From reading the code: an unknown author in `create` is accepted in memory and
  raises `KeyError` in Postgres (outside the contract: precondition).
- Duplicate tags are kept in memory (from reading the code) and fail in Postgres
  with an `IntegrityError` (confirmed by `test_integration_pg.py`). Outside the
  contract: precondition.
- Unverified: case-insensitive `q` uses Python `lower()` in memory and `ILIKE` in Postgres;
  they may disagree on some non-English letters.
