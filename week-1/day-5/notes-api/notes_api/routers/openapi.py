"""Helpers for the generated /docs page."""

from typing import Any

from pydantic import BaseModel


def json_body_docs(model: type[BaseModel]) -> dict[str, Any]:
    """Bodies are read by a dependency, so tell the /docs page about them explicitly."""
    return {
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": model.model_json_schema()}},
        }
    }
