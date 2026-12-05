"""Единая точка LLM chat completion с записью в token_usage."""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, Optional, Tuple

from openai_client.club_chat import ClubChatClient, completion_route

from bot.services.agent_datetime_context import prepend_datetime_context
from bot.services.deepseek_churn_analysis import DEFAULT_MODEL
from storage.db.llm_token_normalize import extract_token_counts_and_extras

logger = logging.getLogger(__name__)


async def logged_deepseek_chat(
    user_storage,
    *,
    user_id: int,
    request_kind: str,
    api_key: str,
    system: str,
    user: str,
    model: str = DEFAULT_MODEL,
    timeout_sec: float = 240.0,
    temperature: float = 0.35,
    max_tokens: Optional[int] = None,
    thinking: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """
    DeepSeek chat/completions с логированием usage.

    thinking: None — default API; ``disabled`` — без reasoning (иначе v4 часто
    съедает весь max_tokens и content обрывается mid-sentence).

    Returns:
        (content_text | None, usage_dict | None)
        usage_dict дополнительно может содержать ``finish_reason``.
    """
    payload: Dict[str, Any] = {
        "model": model,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": prepend_datetime_context(system)},
            {"role": "user", "content": user},
        ],
    }
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    if thinking:
        payload["extra_body"] = {"thinking": {"type": thinking}}

    try:
        client = ClubChatClient(api_key=api_key, timeout=timeout_sec)
        response = await client.create(**payload)
    except Exception as e:
        logger.warning("logged_deepseek_chat %s uid=%s: %s", request_kind, user_id, e)
        return None, None

    provider, model = completion_route(response, model)
    content = response.choices[0].message.content
    finish_reason = response.choices[0].finish_reason
    usage_raw = response.usage.model_dump() if response.usage else None
    if provider == "openai":
        thinking = None

    if user_storage and usage_raw:
        request_id = str(uuid.uuid4())
        try:
            await user_storage.log_llm_completion_usage(
                user_id=int(user_id or 0),
                provider=provider,
                model=model,
                usage=usage_raw,
                request_kind=request_kind,
                request_id=request_id,
                metadata={
                    **(metadata or {}),
                    **({"finish_reason": finish_reason} if finish_reason else {}),
                    **({"thinking": thinking} if thinking else {}),
                },
            )
            pt, ct, tt, *_ = extract_token_counts_and_extras(usage_raw)
            await user_storage.log_interaction(
                user_id=int(user_id or 0),
                event_category="llm",
                event_type=f"{provider}_{model}_{request_kind}",
                data={
                    "provider": provider,
                    "request_id": request_id,
                    "model": model,
                    "request_kind": request_kind,
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "total_tokens": tt,
                    "finish_reason": finish_reason,
                    "thinking": thinking,
                },
                source=provider,
                outcome="success",
            )
        except Exception as e:
            logger.warning("logged_deepseek_chat log failed: %s", e)

    usage_dict = dict(usage_raw) if isinstance(usage_raw, dict) else {}
    if finish_reason:
        usage_dict["finish_reason"] = finish_reason
    text = (content or "").strip() or None
    if finish_reason == "length":
        logger.warning(
            "logged_deepseek_chat %s uid=%s finish=length content_len=%s thinking=%s",
            request_kind,
            user_id,
            len(text or ""),
            thinking,
        )
    return text, usage_dict or None
