"""Персонализированные напоминания о продлении (AI + fallback на шаблон)."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any, Dict, Optional, TYPE_CHECKING
from zoneinfo import ZoneInfo

from openai import AsyncOpenAI

from bot.services.club_schedule_service import fetch_schedule_for_prompt
from bot.services.member_profile_service import build_member_profile_prompt_addon
from bot.texts import ru_subscription_reminder as sub_txt
from bot.texts.prompts.member_renewal_compose import RENEWAL_COMPOSE_SYSTEM
from config import config
from openai_client.agent_verifier_loop import run_with_verifier_retries
from openai_client.member_agent_verifier import extract_allowed_links_from_context
from bot.services.agent_datetime_context import prepend_datetime_context
from openai_client.rag_search_planner import retrieve_for_user_message
from openai_client.member_agents_client import MEMBER_RAG_SETTINGS
from openai_client.club_chat import completion_route
from storage.db.llm_token_normalize import extract_token_counts_and_extras

if TYPE_CHECKING:
    from rag.runtime import RagStack

logger = logging.getLogger(__name__)

CHAT_MODEL = "deepseek-v4-flash"
MSK = ZoneInfo("Europe/Moscow")


async def _log_llm(user_storage, user_id: int, kind: str, response) -> None:
    provider, model = completion_route(response, CHAT_MODEL)
    usage = getattr(response, "usage", None)
    request_id = str(uuid.uuid4())
    await user_storage.log_llm_completion_usage(
        user_id=user_id,
        provider=provider,
        model=model,
        usage=usage,
        request_kind=kind,
        request_id=request_id,
    )
    pt, ct, tt, *_ = extract_token_counts_and_extras(usage)
    await user_storage.log_interaction(
        user_id=user_id,
        event_category="llm",
        event_type=f"{provider}_{model}_{kind}",
        data={
            "request_id": request_id,
            "model": model,
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "total_tokens": tt,
        },
        source=provider,
        outcome="success",
    )


async def generate_renewal_outreach_html(
    *,
    user_storage,
    llm_client: AsyncOpenAI,
    rag_stack: Optional["RagStack"],
    user_id: int,
    first_name: Optional[str],
    reminder: Dict[str, Any],
    license_expires_at: Optional[datetime],
    profile: Optional[Dict[str, Any]] = None,
    branch: Optional[str] = None,
    variant: Optional[str] = None,
) -> str:
    """AI-сообщение о продлении; при ошибке — шаблон REMINDER_CONFIG.

    variant — вариант тестовой когорты удержания (gift_retention_experiment).
    Он не меняет расписание, только содержание письма: см.
    sub_txt.GIFT_EXP_PROMPT_ADDON и docs/gift_retention_experiment.md.
    """
    fallback = sub_txt.personalize_html(reminder["text"], first_name)
    if branch == "silent":
        fallback = sub_txt.personalize_html(
            (
                "{имя}, привет.\n\n"
                "До окончания доступа осталось немного — дата в контексте.\n\n"
                "Загляни в группу: там сейчас живой разговор. Ссылка — в контексте.\n\n"
                "Если захочешь остаться в клубе: /payment"
            ),
            first_name,
        )
    if not config.MEMBER_RENEWAL_AI_ENABLED:
        return fallback

    variant_addon = sub_txt.gift_experiment_prompt_addon(variant)

    days_before = int(reminder.get("days_before") or 0)
    if profile is None:
        profile = await user_storage.get_member_profile(user_id)
    profile_addon = build_member_profile_prompt_addon(profile)
    schedule_addon = await fetch_schedule_for_prompt(user_storage)

    # Персональная скидка. Без этого блока агент не знает ни о скидке, ни о
    # ценах с ней — до появления тестовых когорт письмо о продлении про промо
    # не упоминало вообще, даже когда оно у человека было.
    promo_addon = ""
    try:
        from bot.services.promo_campaign_service import build_promo_agent_addon

        promo_addon = await build_promo_agent_addon(user_storage, user_id)
    except Exception as e:
        logger.warning("renewal promo addon uid=%s: %s", user_id, e)

    anchors_block = ""
    if branch in ("silent", "peeking", None):
        try:
            from bot.services.club_group_anchors import (
                fetch_recent_group_anchors,
                format_anchors_for_hint,
            )

            anchors = await fetch_recent_group_anchors(
                user_storage.pool,
                club_group_id=int(config.CLUB_GROUP_ID or 0),
                exclude_topic_id=int(config.CLUB_DIGEST_TOPIC_ID or 0),
            )
            anchors_block = format_anchors_for_hint(anchors)
        except Exception as e:
            logger.warning("renewal anchors uid=%s: %s", user_id, e)

    retrieved, golden_block = "", ""
    rag_query = (
        f"продление подписки клуб участник темы ценность "
        f"осталось {days_before} дней"
    )
    if branch == "silent":
        rag_query = "жизнь группы общение эфир тема приглашение в чат"
    if rag_stack is not None:
        try:
            retrieved, golden_block, _, _ = await retrieve_for_user_message(
                rag_stack,
                rag_query,
                llm_client=llm_client,
                llm_model=CHAT_MODEL,
                history_tail=None,
                settings=MEMBER_RAG_SETTINGS,
                user_id=user_id,
                user_storage=user_storage,
            )
        except Exception as e:
            logger.warning("renewal RAG uid=%s: %s", user_id, e)

    exp_str = ""
    if license_expires_at:
        exp = license_expires_at
        if isinstance(exp, datetime):
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=MSK)
            exp_str = exp.astimezone(MSK).strftime("%d.%m.%Y")

    user_block = (
        f"Ветка (жизнь в группе): {branch or '—'}\n"
        f"Дней до конца оплаченного периода: {days_before}\n"
        f"Дата окончания (МСК): {exp_str or '—'}\n"
        f"Имя: {first_name or 'участник'}\n\n"
        f"{profile_addon}\n\n{schedule_addon}\n\n"
    )
    if anchors_block:
        user_block += f"{anchors_block}\n\n"
    if promo_addon:
        user_block += f"{promo_addon}\n\n"
    if variant_addon:
        user_block += f"{variant_addon}\n\n"
    user_block += (
        f"ЭТАЛОН (тон и структура, не копировать дословно):\n"
        f"{fallback}\n\n"
    )
    if retrieved:
        user_block += f"Фрагменты материалов клуба:\n{retrieved[:8000]}\n"

    verification_context = "\n\n".join(
        p
        for p in (
            profile_addon,
            schedule_addon,
            retrieved,
            fallback,
            anchors_block,
            promo_addon,
        )
        if p
    )
    allowed_links = list(
        extract_allowed_links_from_context(retrieved, golden_block, anchors_block)
    )

    async def _generate(extra: str = "") -> Optional[str]:
        sys = prepend_datetime_context(RENEWAL_COMPOSE_SYSTEM + (extra or ""))
        resp = await llm_client.chat.completions.create(
            model=CHAT_MODEL,
            messages=[
                {"role": "system", "content": sys},
                {"role": "user", "content": user_block},
            ],
            temperature=0.65,
            max_tokens=1200,
        )
        await _log_llm(user_storage, user_id, "renewal_compose", resp)
        return resp.choices[0].message.content

    if not config.MEMBER_AGENT_VERIFIER_ENABLED:
        draft = await _generate()
        return (draft or "").strip() or fallback

    draft = await run_with_verifier_retries(
        generate=_generate,
        verify_kwargs={
            "client": llm_client,
            "user_message": f"напоминание о продлении за {days_before} дней",
            "verification_context": verification_context,
            "allowed_links": allowed_links,
            "user_id": user_id,
            "user_storage": user_storage,
        },
        max_retries=config.MEMBER_AGENT_VERIFIER_MAX_RETRIES,
        fallback=fallback,
        user_id=user_id,
    )
    return (draft or "").strip() or fallback
