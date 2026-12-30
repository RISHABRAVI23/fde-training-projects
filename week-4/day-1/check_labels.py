"""Checks the FORMAT of labelled_notes.json: python check_labels.py

It cannot tell whether a label is right. That is your judgement, made before seeing any model's answer.
"""

import json
import sys
from collections import Counter
from pathlib import Path

TAGS = (
    "work",
    "personal",
    "ideas",
    "finance",
    "health",
    "learning",
    "shopping",
    "travel",
)
WANTED = 25
MIN_PER_TAG = 3


def check(notes: list[dict]) -> tuple[list[str], Counter]:
    """What is wrong or unfinished, and how often each tag is used."""
    problems = []
    used: Counter = Counter()
    titles = Counter(note["title"].strip().lower() for note in notes)
    for number, note in enumerate(notes, start=1):
        title, tags = note["title"].strip(), note["tags"]
        if not title:
            problems.append(f"note {number}: not written yet ({note['kind']})")
            continue
        if titles[title.lower()] > 1:
            problems.append(f"note {number}: another note has the same title")
        if tags is None:
            problems.append(f"note {number}: not labelled yet")
            continue
        if len(tags) > 3 or len(set(tags)) != len(tags):
            problems.append(f"note {number}: use at most 3 different tags")
        unknown = [tag for tag in tags if tag not in TAGS]
        if unknown:
            problems.append(f"note {number}: unknown tags {unknown}")
        used.update(set(tags) & set(TAGS))
    if len(notes) != WANTED:
        problems.append(f"{len(notes)} notes, but {WANTED} are needed")
    return problems, used


if __name__ == "__main__":
    path = Path(__file__).with_name("labelled_notes.json")
    problems, used = check(json.loads(path.read_text(encoding="utf-8")))
    for problem in problems:
        print(problem)
    print("\nnotes per tag:")
    for tag in TAGS:
        few = "" if used[tag] >= MIN_PER_TAG else f"   <- fewer than {MIN_PER_TAG}"
        print(f"  {tag:<9} {used[tag]}{few}")
    ready = not problems and all(used[tag] >= MIN_PER_TAG for tag in TAGS)
    print("\nready" if ready else "\nnot ready yet")
    sys.exit(0 if ready else 1)
