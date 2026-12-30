import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest
from repair_loop import InvalidModelOutput, get_tags

# The stub lives in last week's folder.
sys.path.insert(0, str(Path(__file__).parents[2] / "week-3" / "day-2"))
from stub_model_server import Delays, create_app

PROMPT = "Tag this note"


def reply(tags=("work",), summary="Finish the report.") -> str:
    return json.dumps({"tags": list(tags), "summary": summary, "language": "en"})


class FakeModel:
    """Gives the prepared replies in order and remembers the prompts it was sent."""

    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    async def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.replies.pop(0)


def test_valid_output_needs_one_call():
    model = FakeModel(reply())
    assert asyncio.run(get_tags(model, PROMPT)).tags == ["work"]
    assert model.prompts == [PROMPT]


@pytest.mark.parametrize(
    "bad",
    [
        reply(tags=["urgent"]),
        reply(tags=["work", "personal", "ideas", "work"]),
        reply(summary="word " * 41),
        '{"tags": ["work"]}',
        '{"tags": ["work"',
        "",
    ],
    ids=["unknown tag", "4 tags", "41 words", "missing fields", "cut off", "empty"],
)
def test_invalid_output_is_repaired(bad):
    model = FakeModel(bad, reply())
    assert asyncio.run(get_tags(model, PROMPT)).tags == ["work"]
    assert len(model.prompts) == 2


def test_40_words_is_allowed():
    model = FakeModel(reply(summary="word " * 40))
    asyncio.run(get_tags(model, PROMPT))
    assert len(model.prompts) == 1


def test_repair_prompt_has_the_request_the_output_and_the_error():
    bad = reply(tags=["urgent"])
    model = FakeModel(bad, reply())
    asyncio.run(get_tags(model, PROMPT))
    repair = model.prompts[1]
    assert PROMPT in repair
    assert bad in repair
    assert "tags.0" in repair  # where the problem is


def test_second_failure_is_a_typed_error_without_note_text():
    bad = reply(tags=["SECRET NOTE TEXT"])
    model = FakeModel(bad, bad)
    with pytest.raises(InvalidModelOutput) as caught:
        asyncio.run(get_tags(model, PROMPT))
    assert len(model.prompts) == 2  # never a third call
    assert "SECRET" not in str(caught.value)
    assert "SECRET" not in str(caught.value.__cause__)


def test_a_network_failure_is_not_treated_as_bad_output():
    async def broken(prompt: str) -> str:
        raise httpx.ConnectError("no network")

    with pytest.raises(httpx.ConnectError):
        asyncio.run(get_tags(broken, PROMPT))


def test_stub_malformed_output_fault():
    calls = 0

    async def call_stub(prompt: str) -> str:
        nonlocal calls
        calls += 1
        transport = httpx.ASGITransport(app=create_app(Delays(token=0)))
        async with httpx.AsyncClient(transport=transport, base_url="http://stub") as c:
            response = await c.post("/v1/chat", json={"message": prompt})
        response.raise_for_status()
        for line in response.text.splitlines():
            if line.startswith("data: "):
                event = json.loads(line.removeprefix("data: "))
                if event["type"] == "tool_call":
                    return event["arguments"]  # the broken JSON
        raise AssertionError("the stub sent no tool call")

    with pytest.raises(InvalidModelOutput):
        asyncio.run(get_tags(call_stub, "!bad_tool tag this note"))
    assert calls == 2
