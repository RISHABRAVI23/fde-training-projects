"""Builds the model client that the settings ask for. Used by the API and by the worker."""

import httpx

from notes_api.claude_client import ClaudeModelClient
from notes_api.gemini_client import GeminiModelClient
from notes_api.metered_client import MeteredModelClient
from notes_api.model_client import TIMEOUT, StubModelClient
from notes_api.model_settings import ClaudeSettings, GeminiSettings, ModelSettings
from notes_api.prompts import Prompt


def make_model_client(
    settings: ModelSettings,
    prompt: Prompt,
    *,
    transport: httpx.AsyncBaseTransport | None = None,  # tests pass a fake one
) -> StubModelClient | MeteredModelClient:
    if isinstance(settings, ClaudeSettings):
        return ClaudeModelClient(settings, prompt, transport=transport)
    if isinstance(settings, GeminiSettings):
        return GeminiModelClient(settings, prompt, transport=transport)
    # The stub answers with fixed text, so it has no use for a prompt.
    return StubModelClient(
        httpx.AsyncClient(base_url=settings.url, timeout=TIMEOUT, transport=transport)
    )
