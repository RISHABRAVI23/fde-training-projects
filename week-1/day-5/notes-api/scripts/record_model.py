"""Record real model replies for the tests. Apart from bad_key, THIS CAN COST A LITTLE MONEY.

    python -m scripts.record_model gemini/bad_key       # free, needs no key
    python -m scripts.record_model gemini/tag_english   # needs GEMINI_API_KEY
    python -m scripts.record_model gemini               # every Gemini case

Run it by hand after changing a prompt or the model. Read the new files before committing them.
No test and no CI job runs it. The notes it sends are invented: see tests/recordings.py.
"""

import json
import os
import sys
from datetime import UTC, datetime
from decimal import Decimal

import httpx
from notes_api.model_settings import MILLION
from notes_api.prompts import load_prompt
from notes_api.tagging import TAGGING_PROMPT, InvalidModelOutput, UnusableReply
from tests.recordings import CASES, KEY_NAMES, Case, RecordingTransport

MADE_UP_KEY = "not-a-real-key"


def most_it_can_cost(case: Case) -> Decimal:
    """Two calls (a repair) that use every allowed token. Input is guessed high: 1 token per byte."""
    if not case.needs_key:
        return Decimal(0)
    prompts = load_prompt(TAGGING_PROMPT).text + load_prompt("assistant_v1").text
    given = len((prompts + case.sent).encode()) + case.max_tokens  # + the first reply
    prices = case.model.prices
    dearest = max(prices.input, prices.cache_write)
    return 2 * (given * dearest + case.max_tokens * prices.output) / MILLION


def record(case: Case, api_key: str) -> bool:
    transport = RecordingTransport(httpx.AsyncHTTPTransport())
    try:
        result: object = case.run(case.settings(api_key), transport)
    except (InvalidModelOutput, UnusableReply) as error:
        result = error  # a real reply all the same: save it, and the test will show it
    except Exception as error:  # noqa: BLE001  # report it, then go on to the next case
        print(f"{case.name}: NOT saved, {type(error).__name__}: {error}")
        return False
    statuses = [exchange["status"] for exchange in transport.exchanges]
    if transport.incomplete or not statuses or set(statuses) != {case.status}:
        print(f"{case.name}: NOT saved, expected HTTP {case.status}, got {statuses}")
        return False
    recording = {
        "recorded_on": datetime.now(UTC).date().isoformat(),
        "exchanges": transport.exchanges,
    }
    case.path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(recording, ensure_ascii=False, indent=2) + "\n"
    case.path.write_text(text, encoding="utf-8", newline="\n")
    print(f"{case.name}: saved to {case.path}\n  {result!r}")
    return True


def _chosen(name: str) -> list[Case]:
    """A case by its name, or every case of a provider."""
    return [c for c in CASES.values() if name in (c.name, c.name.split("/")[0])]


def main(names: list[str]) -> int:
    if os.environ.get("CI"):
        print("Not in CI: recording costs money.")
        return 1
    unknown = [name for name in names if not _chosen(name)]
    if unknown:
        print(f"Unknown: {', '.join(unknown)}. Choose from: {', '.join(CASES)}")
        return 1
    cases = [case for name in names or CASES for case in _chosen(name)]
    paid = [case for case in cases if case.needs_key]
    keys = {
        name: os.environ.get(name, "").strip()
        for name in {KEY_NAMES[case.model] for case in paid}
    }
    missing = [name for name, key in keys.items() if not key]
    if missing:
        print(f"Set {missing[0]} first. Only bad_key can be recorded without a key.")
        return 1
    if paid:
        most = sum(most_it_can_cost(case) for case in paid)
        models = ", ".join(sorted({case.model.model for case in paid}))
        print(f"{len(paid)} case(s) with {models}: at most about ${most:.3f},")
        print("or nothing when the key is on a free tier.")
        if input("Type yes to go on: ").strip() != "yes":
            print("Stopped. Nothing was sent.")
            return 1
    saved = [
        record(case, keys[KEY_NAMES[case.model]] if case.needs_key else MADE_UP_KEY)
        for case in cases
    ]
    return 0 if all(saved) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
