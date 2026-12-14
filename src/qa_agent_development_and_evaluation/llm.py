"""Thin wrappers around the OpenAI chat and embeddings APIs, shared by the tools, the agent
and the evaluation.

Anything with a ``complete(messages) -> str`` method can stand in for the chat client, and
anything with an ``embed(texts) -> array`` method for the embedder (the tests use fakes), so
no other module talks to OpenAI directly.
"""

from __future__ import annotations

import os
from typing import Protocol

import numpy as np
from dotenv import load_dotenv

from qa_agent_development_and_evaluation import config

Message = dict[str, str]  # {"role": "system" | "user" | "assistant", "content": "..."}


class ChatModel(Protocol):
    model: str

    def complete(self, messages: list[Message]) -> str: ...


class Embedder(Protocol):
    model: str

    def embed(self, texts: list[str]) -> np.ndarray: ...


def _openai_client():
    from openai import OpenAI  # imported here so tests with fakes don't need a key

    load_dotenv(config.ENV_FILE)
    if not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError(
            "OPENAI_API_KEY is not set. Run `cp .env.example .env` at the project root "
            "and put your key in .env (see README)."
        )
    return OpenAI()


class OpenAIChat:
    """Chat completions with temperature 0, so repeated runs give (nearly) the same output."""

    def __init__(
        self,
        model: str | None = None,
        temperature: float = 0.0,
        model_env: str = "OPENAI_MODEL",
        default_model: str = config.DEFAULT_OPENAI_MODEL,
    ) -> None:
        self._client = _openai_client()  # loads .env first, so a model set there is seen below
        self.model = model or os.environ.get(model_env, default_model)
        self.temperature = temperature

    def complete(self, messages: list[Message]) -> str:
        response = self._client.chat.completions.create(
            model=self.model, messages=messages, temperature=self.temperature
        )
        return response.choices[0].message.content or ""


class OpenAIEmbedder:
    """OpenAI embeddings, returned as an (n, dim) float32 array, sent in batches."""

    def __init__(self, model: str | None = None, batch_size: int = 500) -> None:
        self._client = _openai_client()
        self.model = model or os.environ.get("OPENAI_EMBEDDING_MODEL", config.DEFAULT_EMBEDDING_MODEL)
        self.batch_size = batch_size

    def embed(self, texts: list[str]) -> np.ndarray:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            response = self._client.embeddings.create(model=self.model, input=batch)
            vectors += [item.embedding for item in sorted(response.data, key=lambda d: d.index)]
        return np.asarray(vectors, dtype=np.float32)
