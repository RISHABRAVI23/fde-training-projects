"""POST /assistant/chat: ask the assistant, and read the answer as it is written."""

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from notes_api.assistant import relay
from notes_api.deps import authed_body_of, current_user_no_session, get_model_client
from notes_api.model_client import ModelClient
from notes_api.schemas import ChatIn
from notes_api.store import User

router = APIRouter()


@router.post("/assistant/chat", response_class=StreamingResponse)
async def chat(
    user: Annotated[User, Depends(current_user_no_session)],
    client: Annotated[ModelClient, Depends(get_model_client)],
    body: Annotated[ChatIn, Depends(authed_body_of(ChatIn))],
) -> StreamingResponse:
    """The answer as Server-Sent Events (notes_api/stream_contract.py). Once the stream has begun
    the status is already 200, so failures of the model arrive as an `error` event."""
    return StreamingResponse(
        relay(client, body.message, user.id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",  # asks nginx-style proxies not to collect the stream
        },
    )
