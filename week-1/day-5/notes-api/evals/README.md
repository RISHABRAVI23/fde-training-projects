# Retrieval evals

Measures how well search finds the right notes for a question. Week 4's vector and hybrid search
have to beat these numbers.

## Status

- `corpus/synthetic.jsonl`: 147 invented notes, **written by AI** as a stand-in, because the
  practice corpus has not arrived yet. Three users (asha, ben, chloe), some notes shared.
- `draft/questions.jsonl`: 30 questions, **written by AI**, to prove the harness works. AI also
  wrote the notes they ask about, so their scores are **not a baseline**.
- `golden/questions.jsonl`: does not exist yet. Written by hand, never by Claude. Its numbers are the
  baseline. A hook blocks Claude from changing it, but only in sessions opened in the `FDE Training`
  folder: this repo has no hooks of its own.

## Set up (once)

From this folder's parent (`notes-api`), with the repo's `.venv` active and the database running
(`docker compose up -d` in `week-1/day-5`), in Git Bash:

```
pip install -r evals/requirements.txt
docker exec day-5-db-1 psql -U app -d shop -c "CREATE DATABASE notes_eval"
export EVAL_DATABASE_URL=postgresql+psycopg://app:app_dev_password@127.0.0.1:15432/notes_eval
DATABASE_URL=$EVAL_DATABASE_URL alembic upgrade head
```

Every run **empties** this database and loads the corpus again. It refuses any database whose name
does not end in `_eval`.

## Run

```
python -m evals.run                                           # the golden set
python -m evals.run --questions evals/draft/questions.jsonl   # the draft questions
python -m pytest evals/tests
```

A run prints the report and saves it in `evals/runs/` as `.md`, with all the details as `.json`:
commit, seed, library versions, fingerprints of both input files, and what each question returned.
Compare two runs only if their fingerprints match. Exit code 1 means a note was leaked, 2 means bad
input or setup.

## Writing the golden set

One JSON object per line:

```
{"id": "g01", "user": "ben", "kind": "paraphrase", "question": "...", "grades": {"churn": 2, "harbour-call": 1}}
{"id": "g02", "user": "ben", "kind": "blocked", "question": "...", "blocked": ["pay-review"]}
{"id": "g03", "user": "ben", "kind": "no_answer", "question": "..."}
```

- `grades`: 2 = answers the question, 1 = partly relevant. Use the ids from the corpus file.
- `kind`: `paraphrase` (at least 8), `exact_term` (5), `multi_part` (4), `no_answer` (3),
  `blocked` (3), and `keyword` for the rest.
- `blocked`: the note that answers it, which this user may not read.

The files are checked before a run: unknown ids, wrong grades, and answers the user cannot read (or
"blocked" notes they can) are refused with the line or question named. The number of questions per
kind is not checked.

## Definitions

Written out in `metrics.py` and printed in every report. The choices that differ elsewhere:

| Choice | Here |
|---|---|
| Relevant, for recall and MRR | grade 1 or 2 |
| nDCG gain and discount | 2^grade - 1, and log2(rank + 1) |
| MRR and nDCG cutoff | top 10 |
| precision@k when fewer than k come back | still divided by k |
| Questions with no relevant note | left out of the averages, reported separately |
| Interval | 95% percentile bootstrap over questions, 10,000 resamples, fixed seed |

## Design choices

- **Through `NoteService`, not SQL inserts.** Search vectors and shares are the real ones. Fixed
  ids and times, because search breaks ties by them.
- **Postgres search is measured as it is.** It needs every meaningful word to be in the note, so
  whole sentences often find nothing. Matching any word instead would be a third retriever, not a
  change to this one.
- **TF-IDF filters by permission before ranking.** After ranking, hidden notes would take places in
  the top 10 and affect the word weights.
- **Leaks are checked against the corpus file,** not by asking the app, which could repeat its own
  mistake. For blocked questions the note's owner asks too: if the owner cannot find the note
  either, "it did not leak" proves nothing.

## Limits

- With about 24 scored questions, intervals are wide. Small differences mean little.
- The two retrievers differ in more than scoring: Postgres stems words and weights titles, TF-IDF
  does neither. The comparison is between systems, not between formulas.
- Three metrics are compared at once, so one "excludes zero" is weaker evidence than it looks.
- No-answer questions only show whether a retriever returned nothing. There is no score cutoff.
- CI does not run these tests yet: it installs neither `requirements.txt` here nor `notes_eval`.
