"""Runs the server as a real separate process, the way a client would."""

import json
import subprocess
import sys
from pathlib import Path

SERVER = Path(__file__).with_name("jsonrpc_server.py")


def run_server(text: str) -> list[dict]:
    done = subprocess.run(
        [sys.executable, str(SERVER)],
        input=text.encode("utf-8"),
        capture_output=True,
        timeout=20,
        check=False,  # the assert below shows stderr, which is more useful
    )
    assert done.returncode == 0, done.stderr.decode()
    return [json.loads(line) for line in done.stdout.splitlines()]


def test_replies_in_order_and_stays_silent_for_notifications():
    replies = run_server(
        '{"jsonrpc":"2.0","id":7,"method":"math.add","params":{"a":2,"b":3}}\n'
        '{"jsonrpc":"2.0","method":"math.add","params":{"a":1,"b":1}}\n'
        '{"id": 4,\n'
        '{"jsonrpc":"2.0","id":8,"method":"text.word_count","params":{"text":"a b"}}\n'
    )
    assert [r["id"] for r in replies] == [7, None, 8]
    assert replies[0]["result"] == 5
    assert replies[1]["error"]["code"] == -32700
    assert replies[2]["result"] == 2


def test_no_input_gives_no_output():
    assert run_server("") == []


def test_non_latin_text():
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "text.word_count",
        "params": {"text": "नमस्ते दुनिया"},
    }
    replies = run_server(json.dumps(message, ensure_ascii=False) + "\n")
    assert replies[0]["result"] == 2
