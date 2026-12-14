"""Thin wrapper around the OpenAI chat API, shared by the tools, the agent and the evaluation.

Anything with a ``complete(messages) -> str`` method can stand in for the real client
(the tests use a scripted fake), so no other module talks to OpenAI directly.
"""

from __future__ import annotations

import os
from typing import Protocol

from dotenv import load_dotenv

from qa_agent_development_and_evaluation import config

Message = dict[str, str]  # {"role": "system" | "user" | "assistant", "content": "..."}


class ChatModel(Protocol):
    model: str

    def complete(self, messages: list[Message]) -> str: ...


class OpenAIChat:
    """Chat completions with temperature 0, so repeated runs give (nearly) the same output."""

    def __init__(self, model: str | None = None, temperature: float = 0.0) -> None:
        from openai import OpenAI  # imported here so tests with a fake model don't need a key

        load_dotenv(config.ENV_FILE)
        if not os.environ.get("OPENAI_API_KEY"):
            raise RuntimeError(
                "OPENAI_API_KEY is not set. Put OPENAI_API_KEY=... in a .env file at the "
                "project root (see README)."
            )
        self.model = model or os.environ.get("OPENAI_MODEL", config.DEFAULT_OPENAI_MODEL)
        self.temperature = temperature
        self._client = OpenAI()

    def complete(self, messages: list[Message]) -> str:
        response = self._client.chat.completions.create(
            model=self.model, messages=messages, temperature=self.temperature
        )
        return response.choices[0].message.content or ""
