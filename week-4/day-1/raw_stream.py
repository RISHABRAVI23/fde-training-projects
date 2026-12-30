import asyncio
import codecs
import json

import httpx

URL = "http://127.0.0.1:9100/v1/chat"


class SseParser:
    def __init__(self) -> None:
        self.decoder = codecs.getincrementaldecoder("utf-8")()
        self.buffer = ""
        self.event_type = ""
        self.data_lines: list[str] = []

    def push(self, chunk: bytes) -> list[tuple[str, str]]:
        events = []
        self.buffer += self.decoder.decode(chunk)
        lines = self.buffer.split("\n")
        self.buffer = lines.pop()
        for raw_line in lines:
            line = raw_line.removesuffix("\r")
            if line == "":
                if len(self.data_lines):
                    events.append(
                        (self.event_type or "message", "\n".join(self.data_lines))
                    )
                self.event_type = ""
                self.data_lines = []
            if line.startswith("event:"):
                self.event_type = line.removeprefix("event:").removeprefix(" ")
            if line.startswith("data:"):
                self.data_lines.append(line.removeprefix("data:").removeprefix(" "))

        return events


async def main(message: str) -> None:
    parser = SseParser()
    timeout = httpx.Timeout(10.0, read=30.0)  # read = longest silence allowed

    finished = False
    async with (
        httpx.AsyncClient(timeout=timeout) as client,
        client.stream("POST", URL, json={"message": message}) as response,
    ):
        response.raise_for_status()  # turns a 4xx or 5xx into an exception
        async for chunk in response.aiter_bytes():
            events = parser.push(chunk)
            for event, data in events:
                parsed_data = json.loads(data)
                if event == "text_delta":
                    print(parsed_data.get("text"), end="", flush=True)
                elif event == "message_end":
                    finished = True
                elif event == "error":
                    print(parsed_data.get("message"))
    if not finished:
        print("\n[warning: the answer is incomplete]")


asyncio.run(main("hello"))
asyncio.run(main("!cut_off hello"))
asyncio.run(main("!error_midway hello"))
