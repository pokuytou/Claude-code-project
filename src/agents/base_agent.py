"""Base agent class with shared infrastructure: logging, error handling, retries."""

from __future__ import annotations

import os
import time
from abc import ABC, abstractmethod
from typing import Any

import anthropic
import structlog
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = structlog.get_logger()


def _build_anthropic_client() -> anthropic.Anthropic:
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise EnvironmentError("ANTHROPIC_API_KEY is not set.")
    return anthropic.Anthropic(api_key=api_key)


# Module-level singleton — agents share one client instance.
_client: anthropic.Anthropic | None = None


def get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = _build_anthropic_client()
    return _client


# Default model — can be overridden per agent via env or constructor.
DEFAULT_MODEL = os.environ.get("UTOPYAAI_MODEL", "claude-opus-4-7")

# Retry configuration for transient API errors (rate-limit, 5xx).
CLAUDE_RETRY_POLICY = dict(
    retry=retry_if_exception_type(
        (anthropic.RateLimitError, anthropic.InternalServerError)
    ),
    wait=wait_exponential(multiplier=1, min=2, max=30),
    stop=stop_after_attempt(4),
    reraise=True,
)


class BaseAgent(ABC):
    """Abstract base for all UTOPYAAI pipeline agents."""

    name: str = "BaseAgent"
    model: str = DEFAULT_MODEL

    def __init__(self, model: str | None = None) -> None:
        self.model = model or self.__class__.model
        self.client = get_client()
        self.log = structlog.get_logger(agent=self.name)

    def _log_api_usage(self, usage: Any, context: str = "") -> None:
        self.log.info(
            "claude_api_usage",
            context=context,
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
            cache_read=getattr(usage, "cache_read_input_tokens", 0),
            cache_created=getattr(usage, "cache_creation_input_tokens", 0),
        )

    @abstractmethod
    def run(self, *args: Any, **kwargs: Any) -> Any:
        """Execute the agent's primary task."""
