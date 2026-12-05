"""Text completions for the club, with a separate deadline for each provider."""

import asyncio
import json
from ai_cost_events import record, record_response

import logging
import os
from types import SimpleNamespace

from openai import APIConnectionError, APIError, AsyncOpenAI

logger = logging.getLogger(__name__)


def completion_route(response, requested_model):
    model = getattr(response, "model", None)
    if not isinstance(model, str) or not model:
        model = requested_model
    return ("deepseek" if model.startswith("deepseek") else "openai"), model


class ClubChatClient:
    """Expose the chat.completions interface used by the club's text services."""

    def __init__(self, *, api_key, timeout):
        self.deepseek_key = api_key
        self.timeout = timeout
        self.chat = SimpleNamespace(completions=self)

    async def create(self, *, model, timeout=None, **options):
        limit = timeout or self.timeout
        if self.deepseek_key:
            try:
                return await _request(
                    self.deepseek_key, "https://api.deepseek.com/v1", model, limit, options
                )
            except (APIError, asyncio.TimeoutError, EmptyCompletion, json.JSONDecodeError) as exc:
                logger.warning("DeepSeek %s unavailable: %s (status=%s)",
                               model, type(exc).__name__, getattr(exc, "status_code", None))

        key = (os.getenv("OPENAI_API_KEY") or "").strip()
        if not key:
            raise RuntimeError("OpenAI fallback requires OPENAI_API_KEY")
        model = (os.getenv("OPENAI_CHAT_MODEL") or "").strip() or "gpt-4o-mini"
        options.pop("extra_body", None)  # DeepSeek-specific thinking controls
        response = await _request(key, "https://api.openai.com/v1", model, limit, options)
        logger.info("OpenAI fallback completed with %s", response.model)
        return response


class EmptyCompletion(ValueError):
    pass


async def _request(key, base_url, model, timeout, options):
    async with AsyncOpenAI(api_key=key, base_url=base_url, timeout=timeout, max_retries=0) as client:
        try:
            response = await asyncio.wait_for(
                client.chat.completions.create(model=model, **options), timeout
            )
        except (APIConnectionError, asyncio.TimeoutError):
            provider = "deepseek" if "deepseek" in base_url else "openai"
            record(os.getenv("DB_NAME"), provider, model, "connection_interrupted", unresolved=True)
            raise
    choices = getattr(response, "choices", None)
    message = getattr(choices[0], "message", None) if choices else None
    if not (getattr(message, "content", None) or "").strip():
        record_response(response, model, "empty_completion")
        raise EmptyCompletion(f"{model} returned empty content")
    return response
