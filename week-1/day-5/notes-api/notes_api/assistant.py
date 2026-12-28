"""Relays one model reply to one browser, as Server-Sent Events.

Two things run side by side:
- the PUMP, a task that reads the model and puts events in a small queue;
- the RELAY, which takes events from the queue and sends them, or a heartbeat when it is quiet.

They are separate so that a heartbeat can be sent while the model is still thinking. When the
browser goes away the relay is stopped, and it cancels the pump, which closes the model call.

No web framework or storage imports here.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing

from notes_api.model_client import ModelClient, ModelError
from notes_api.stream_contract import StreamError, StreamEvent

log = logging.getLogger("notes_api.assistant")
usage_log = logging.getLogger("notes_api.usage")

HEARTBEAT = ": keep-alive\n\n"
HEARTBEAT_SECONDS = 10.0
ENDINGS = {"message_end", "error"}  # the last event of every reply is one of these


def to_sse(event: StreamEvent) -> str:
    return f"event: {event.type}\ndata: {event.model_dump_json()}\n\n"


class _Usage:
    """What one call cost, logged exactly once however it ends."""

    def __init__(self, user_id: uuid.UUID) -> None:
        self._user_id = user_id
        self._started = time.perf_counter()
        self._deltas = 0
        self._counts: tuple[int, int] | None = None
        self._outcome = "failed"
        self._ended = False

    def saw(self, event: StreamEvent) -> None:
        self._ended = event.type in ENDINGS
        if event.type == "text_delta":
            self._deltas += 1
        elif event.type == "message_end":
            self._counts = (event.input_tokens, event.output_tokens)
            self._outcome = "completed"

    def cancelled(self) -> None:
        # The whole reply had arrived and only the clean-up was interrupted: not a cancelled call.
        if not self._ended:
            self._outcome = "cancelled"
            log.info("the browser went away: model call cancelled")

    def record(self) -> None:
        # The exact counts arrive only in message_end. Without it we know only how many pieces
        # of text we received: an estimate, and marked as one. The model still charges for them.
        if self._counts is not None:
            input_tokens, output_tokens = self._counts
            counts = f"input_tokens={input_tokens} output_tokens={output_tokens}"
        else:
            counts = f"input_tokens=unknown output_tokens~{self._deltas}"
        usage_log.info(
            "user=%s outcome=%s %s seconds=%.2f",
            self._user_id,
            self._outcome,
            counts,
            time.perf_counter() - self._started,
        )


async def _pump(
    client: ModelClient,
    message: str,
    user_id: uuid.UUID,
    queue: asyncio.Queue[StreamEvent],
) -> None:
    """Always puts exactly one ending (message_end or error) last, unless it is cancelled."""
    usage = _Usage(user_id)
    try:
        async with aclosing(client.stream(message)) as events:
            async for event in events:
                usage.saw(event)
                await queue.put(event)
                if event.type in ENDINGS:
                    break
    except asyncio.CancelledError:
        usage.cancelled()
        raise
    except ModelError as error:
        await queue.put(
            StreamError(
                code=error.code,
                message=error.message,
                retryable=error.retryable,
                retry_after_seconds=error.retry_after,
            )
        )
    except Exception:
        log.exception("unexpected failure while reading the model")
        await queue.put(
            StreamError(
                code="internal", message="Something went wrong.", retryable=False
            )
        )
    finally:
        usage.record()


async def relay(
    client: ModelClient,
    message: str,
    user_id: uuid.UUID,
    *,
    heartbeat_seconds: float = HEARTBEAT_SECONDS,
) -> AsyncIterator[str]:
    # Small on purpose: if the browser reads slowly, the pump waits instead of filling memory.
    queue: asyncio.Queue[StreamEvent] = asyncio.Queue(maxsize=16)
    pump = asyncio.create_task(_pump(client, message, user_id, queue))
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), heartbeat_seconds)
            except TimeoutError:
                yield HEARTBEAT
                continue
            yield to_sse(event)
            if event.type in ENDINGS:
                await pump  # let it close the model connection and log the usage
                return
    finally:
        pump.cancel()  # does nothing if it has already finished
