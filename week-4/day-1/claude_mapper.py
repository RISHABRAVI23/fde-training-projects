class ClaudeMapper:
    def __init__(self) -> None:
        self.input_tokens = 0
        self.output_tokens = 0

    def map(self, event: str, data: dict) -> dict | None:
        """Return one event in our contract, or None if there is nothing to send."""
        if event == "message_start":
            self.input_tokens = data["message"]["usage"]["input_tokens"]
            return {"type": "message_start", "message_id": data["message"]["id"]}
        if event == "content_block_delta" and data["delta"]["type"] == "text_delta":
            return {"type": "text_delta", "text": data["delta"]["text"]}
        if event == "message_delta":
            self.output_tokens = data["usage"]["output_tokens"]
            return None
        if event == "message_stop":
            return {
                "type": "message_end",
                "input_tokens": self.input_tokens,
                "output_tokens": self.output_tokens,
            }
        if event == "error":
            return {
                "type": "error",
                "code": "upstream_error",
                "message": "The model has stopped unexpectedly.",
                "retryable": True,
            }

        return None


if __name__ == "__main__":
    sample = [
        ("message_start", {"message": {"id": "msg_1", "usage": {"input_tokens": 12}}}),
        ("ping", {}),
        (
            "content_block_delta",
            {"delta": {"type": "thinking_delta", "thinking": "hmm"}},
        ),
        ("content_block_delta", {"delta": {"type": "text_delta", "text": "Hi "}}),
        ("content_block_delta", {"delta": {"type": "text_delta", "text": "there"}}),
        (
            "message_delta",
            {"delta": {"stop_reason": "max_tokens"}, "usage": {"output_tokens": 5}},
        ),
        ("message_stop", {}),
    ]
    mapper = ClaudeMapper()
    for event, data in sample:
        print(event, "->", mapper.map(event, data))
