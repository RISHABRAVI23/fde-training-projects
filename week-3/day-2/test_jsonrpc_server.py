import json

import jsonrpc_server
from jsonrpc_server import handle_line


def broken(params):
    raise RuntimeError("secret detail")


def test_crash_gives_internal_error(monkeypatch):
    monkeypatch.setitem(
        jsonrpc_server.METHODS, "test.broken", (jsonrpc_server.WordCountParams, broken)
    )
    request = {
        "jsonrpc": "2.0",
        "id": 9,
        "method": "test.broken",
        "params": {"text": "hi"},
    }

    raw_reply = handle_line(json.dumps(request))

    reply = json.loads(raw_reply)
    assert reply["error"]["code"] == -32603
    assert reply["id"] == 9
    assert "secret detail" not in raw_reply


def test_broken_json_gives_parse_error():
    reply = json.loads(handle_line('{"id": 4, "method":'))
    assert reply["error"]["code"] == -32700
    assert reply["id"] is None


def test_gives_invalid_method_error():  # not method not exist error
    reply = json.loads(
        handle_line(json.dumps({"jsonrpc": "2.0", "id": 5, "params": {"a": 2, "b": 3}}))
    )
    assert reply["error"]["code"] == -32600
    assert reply["id"] == 5


def test_gives_json_obj_error():
    reply = json.loads(handle_line("42"))
    assert reply["error"]["code"] == -32600
    assert reply["id"] is None


def test_gives_invalid_jsonrpc_error():
    reply = json.loads(handle_line('{"foo": 1}'))
    assert reply["error"]["code"] == -32600
    assert reply["id"] is None


def test_gives_invalid_params_error():
    reply = json.loads(
        handle_line(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "math.add",
                    "params": {"a": 2, "b": "x"},
                }
            )
        )
    )
    assert reply["error"]["code"] == -32602
    assert reply["id"] == 1


def test_gives_method_not_exist_error():
    reply = json.loads(
        handle_line(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "math.multiply",
                    "params": {"a": 2, "b": "x"},
                }
            )
        )
    )
    assert reply["error"]["code"] == -32601
    assert reply["id"] == 1


def test_notification():
    reply = handle_line(
        json.dumps(
            {"jsonrpc": "2.0", "method": "math.add", "params": {"a": 2, "b": "x"}}
        )
    )
    assert reply is None


def test_valid_word_count_request():
    reply = json.loads(
        handle_line(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "text.word_count",
                    "params": {"text": "hello world"},
                }
            )
        )
    )
    assert reply["result"] == 2
    assert reply["id"] == 1


def test_valid_add_request():
    reply = json.loads(
        handle_line(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "math.add",
                    "params": {"a": 2, "b": 3},
                }
            )
        )
    )
    assert reply["result"] == 5
    assert reply["id"] == 1


if __name__ == "__main__":
    test_crash_gives_internal_error()
    test_broken_json_gives_parse_error()
    test_gives_invalid_method_error()
    test_gives_json_obj_error()
    test_gives_invalid_jsonrpc_error()
    test_gives_invalid_params_error()
    test_gives_method_not_exist_error()
    test_notification()
    test_valid_add_request()
    test_valid_word_count_request()
