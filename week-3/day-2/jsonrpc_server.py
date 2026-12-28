import json
import sys

from contracts import explain_errors
from pydantic import BaseModel, ConfigDict, ValidationError


class AddParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    a: float
    b: float


class WordCountParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


def add(params: AddParams):
    return params.a + params.b


def word_count(params: WordCountParams):
    return len(params.text.split())


METHODS = {
    "math.add": (AddParams, add),
    "text.word_count": (WordCountParams, word_count),
}


def error_reply(request_id, code, message) -> str:
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": message},
        }
    )


def result_reply(request_id, result) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result})


def run_method(parsed_line: dict) -> str:
    # method check
    if parsed_line.get("method") not in METHODS:
        return error_reply(parsed_line.get("id"), -32601, "Not a valid method.")

    # params check
    ParamModel, method = METHODS[parsed_line.get("method")]

    try:
        params = ParamModel.model_validate(parsed_line.get("params", {}))
    except ValidationError as e:
        return error_reply(
            parsed_line.get("id"),
            -32602,
            explain_errors(e, list(ParamModel.model_fields)),
        )

    try:
        result = method(params)
    except Exception as e:  # noqa: BLE001 - any crash must become a -32603 reply
        print(repr(e), file=sys.stderr)
        return error_reply(parsed_line.get("id"), -32603, "Internal Error")

    return result_reply(parsed_line.get("id"), result)


def handle_line(line: str) -> str | None:
    """Take one message; return the reply as JSON text, or None for no reply."""
    try:
        parsed_line = json.loads(line)
    except json.JSONDecodeError:
        return error_reply(None, -32700, "Line is not a valid JSON.")

    if not isinstance(parsed_line, dict):
        return error_reply(None, -32600, "Line is not a valid JSON request.")

    if parsed_line.get("jsonrpc") != "2.0":
        return error_reply(
            parsed_line.get("id"), -32600, "Line is not a valid JSONRPC request."
        )

    if not isinstance(parsed_line.get("method"), str):
        return error_reply(parsed_line.get("id"), -32600, "Not a valid method.")

    reply = run_method(parsed_line)

    if "id" not in parsed_line:
        return None

    return reply


def main() -> None:
    """Read one message per line from standard input; write replies to standard output."""
    # Messages are UTF-8. Windows may otherwise decode piped input as cp1252.
    sys.stdin.reconfigure(encoding="utf-8")

    for line in sys.stdin:
        reply = handle_line(line)
        if reply is not None:
            print(reply, flush=True)


if __name__ == "__main__":
    main()
