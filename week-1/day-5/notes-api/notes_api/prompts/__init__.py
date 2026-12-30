"""Prompts are code: one file per version, changed only through a reviewed pull request.

Never edit a version that has been used: add assistant_v2.txt instead. Every model call logs the
version it used, so a change in quality or cost can be traced to the prompt that caused it.
"""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Prompt:
    version: str
    text: str


def load_prompt(version: str) -> Prompt:
    path = Path(__file__).with_name(f"{version}.txt")
    return Prompt(version, path.read_text(encoding="utf-8").strip())
