"""Персонализация дайджеста клуба для лички."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from bot.services.llm_call_logger import logged_deepseek_chat
from bot.services.llm_request_kinds import CLUB_DIGEST_PERSONALIZE
from bot.services.member_profile_service import build_member_profile_prompt_addon
from bot.services.member_outreach_context import format_dated_history, outreach_profile_addon, repeats_recent_message
from bot.texts.prompts.club_outreach_policy import DIGEST_PERSONALIZE_SYSTEM
from bot.utils.telegram_html import sanitize_telegram_html
from config import config

logger = logging.getLogger(__name__)


def _format_dm_history(messages: List[Dict[str, Any]]) -> str:
    lines = []
    for m in messages[-10:]:
        role = "Участник" if m.get("role") == "user" else "Бот"
        text = (m.get("content") or "").strip()[:800]
        if text:
            lines.append(f"{role}: {text}")
    return "\n".join(lines) or "(нет недавней переписки)"


async def personalize_digest_for_user(
    user_storage,
    *,
    user_id: int,
    base_digest_html: str,
    api_key: str,
    first_name: Optional[str] = None,
) -> Optional[str]:
    profile = await user_storage.get_member_profile(user_id)
    profile_addon = outreach_profile_addon(profile)
    try:
        dm_history = await user_storage.get_member_outreach_history(user_id)
    except Exception:
        logger.exception("digest history unavailable uid=%s — skip", user_id)
        return None
    user_block = (
        f"Имя: {first_name or 'участник'}\n\n"
        f"{profile_addon}\n\n"
        f"Общий дайджест вчерашнего дня в клубе:\n{base_digest_html}\n\n"
        f"Недавние слова участника (единственный источник личных фактов):\n{format_dated_history(dm_history, users_only=True)}\n\n"
        f"Прошлые сообщения (только для проверки повторов, не источник новостей):\n{format_dated_history(dm_history)}"
    )
    raw, usage = await logged_deepseek_chat(
        user_storage,
        user_id=user_id,
        request_kind=CLUB_DIGEST_PERSONALIZE,
        api_key=api_key,
        system=DIGEST_PERSONALIZE_SYSTEM,
        user=user_block,
        temperature=0.55,
        max_tokens=1200,
        # v4 flash thinking иначе съедает budget → текст обрывается mid-sentence
        thinking="disabled",
        timeout_sec=90.0,
    )
    if not raw:
        return None
    finish = (usage or {}).get("finish_reason")
    if finish == "length":
        logger.warning(
            "digest personalize truncated uid=%s len=%s — skip send",
            user_id,
            len(raw),
        )
        return None
    safe = sanitize_telegram_html(raw.strip())
    if repeats_recent_message(safe, dm_history):
        logger.info("digest duplicate uid=%s — skip", user_id)
        return None
    return safe if len(safe) >= 40 else None
