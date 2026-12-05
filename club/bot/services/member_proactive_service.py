"""Проактивные сообщения member-агента: planner + compose + отправка."""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, TYPE_CHECKING
from zoneinfo import ZoneInfo

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramForbiddenError
from openai import AsyncOpenAI

from bot.services.club_schedule_service import (
    collapse_duplicate_schedule_events,
    fetch_schedule_allowed_links,
    fetch_schedule_for_prompt,
)
from bot.services.member_profile_service import (
    after_member_agent_reply,
    build_member_profile_prompt_addon,
)
from bot.services.agent_datetime_context import prepend_datetime_context
from bot.services.club_engagement_policy import decide_club_outreach
from bot.services.member_outreach_context import format_dated_history, outreach_profile_addon, repeats_recent_message
from bot.texts.prompts.member_proactive import (
    PROACTIVE_COMPOSE_SYSTEM,
    PROACTIVE_PLANNER_SYSTEM,
)
from config import config
from openai_client.agent_verifier_loop import run_with_verifier_retries
from openai_client.member_agent_verifier import extract_allowed_links_from_context
from openai_client.rag_search_planner import retrieve_for_user_message
from openai_client.member_agents_client import MEMBER_RAG_SETTINGS
from openai_client.club_chat import completion_route
from storage.db.llm_token_normalize import extract_token_counts_and_extras

if TYPE_CHECKING:
    from rag.runtime import RagStack

logger = logging.getLogger(__name__)

CHAT_MODEL = "deepseek-v4-flash"
MSK = ZoneInfo("Europe/Moscow")


def _strip_json_fence(raw: str) -> str:
    t = (raw or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```(?:json)?\s*", "", t, flags=re.IGNORECASE)
        t = re.sub(r"\s*```\s*$", "", t)
    return t.strip()


def proactive_slug_for_today(today_msk: datetime) -> str:
    return f"proactive_{today_msk.strftime('%Y-%m-%d')}"


async def _log_llm(user_storage, user_id: int, kind: str, response, finish_reason=None) -> None:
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
        metadata={"finish_reason": finish_reason, "thinking": "disabled"},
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
            "finish_reason": finish_reason,
        },
        source=provider,
        outcome="success",
    )


async def plan_proactive_for_user(
    llm_client: AsyncOpenAI,
    user_storage,
    user_id: int,
    *,
    profile: Optional[Dict[str, Any]],
    schedule_addon: str,
    days_to_expiry: Optional[int],
) -> Dict[str, Any]:
    profile_addon = outreach_profile_addon(profile)
    try:
        history = await user_storage.get_member_outreach_history(user_id)
    except Exception:
        logger.exception("proactive history unavailable uid=%s", user_id)
        return {"should_send": False, "goal": "none", "reason": "history_unavailable", "composer_hint": ""}
    user_block = (
        f"user_id: {user_id}\n"
        f"Дней до конца лицензии: {days_to_expiry if days_to_expiry is not None else '—'}\n\n"
        f"{profile_addon}\n\n{schedule_addon}\n\n"
        f"Недавние слова участника:\n{format_dated_history(history, users_only=True)}\n\n"
        f"История касаний (не источник новых фактов):\n{format_dated_history(history)}"
    )
    try:
        resp = await llm_client.chat.completions.create(
            model=CHAT_MODEL,
            messages=[
                {"role": "system", "content": prepend_datetime_context(PROACTIVE_PLANNER_SYSTEM)},
                {"role": "user", "content": user_block},
            ],
            temperature=0.25,
            max_tokens=600,
            extra_body={"thinking": {"type": "disabled"}},
        )
        await _log_llm(user_storage, user_id, "proactive_planner", resp,
                       getattr(resp.choices[0], "finish_reason", None))
        data = json.loads(_strip_json_fence(resp.choices[0].message.content or ""))
        if getattr(resp.choices[0], "finish_reason", None) == "length":
            raise ValueError("truncated planner")
        goals = {"first_week", "pre_air", "content_match", "onboarding", "renewal_warmup", "re_engagement", "life_integration", "none"}
        if not isinstance(data, dict) or type(data.get("should_send")) is not bool or data.get("goal") not in goals:
            raise ValueError("invalid proactive plan")
        return {
            "should_send": data["should_send"],
            "goal": str(data.get("goal") or "none"),
            "reason": str(data.get("reason") or ""),
            "composer_hint": str(data.get("composer_hint") or ""),
        }
    except Exception as e:
        logger.warning("proactive planner uid=%s: %s", user_id, e)
        return {"should_send": False, "goal": "none", "reason": "", "composer_hint": ""}


async def compose_proactive_message(
    *,
    user_storage,
    llm_client: AsyncOpenAI,
    rag_stack: Optional["RagStack"],
    user_id: int,
    plan: Dict[str, Any],
    schedule_addon: str,
    profile: Optional[Dict[str, Any]],
    trusted_links: Optional[List[str]] = None,
) -> Optional[str]:
    profile_addon = outreach_profile_addon(profile)
    try:
        history = await user_storage.get_member_outreach_history(user_id)
    except Exception:
        logger.exception("proactive compose history unavailable uid=%s", user_id)
        return None
    retrieved = ""
    if rag_stack is not None and plan.get("composer_hint"):
        try:
            retrieved, _, _, _ = await retrieve_for_user_message(
                rag_stack,
                plan["composer_hint"],
                llm_client=llm_client,
                llm_model=CHAT_MODEL,
                history_tail=None,
                settings=MEMBER_RAG_SETTINGS,
                user_id=user_id,
                user_storage=user_storage,
            )
        except Exception as e:
            logger.warning("proactive RAG uid=%s: %s", user_id, e)

    user_block = (
        f"Цель проактива: {plan.get('goal')}\n"
        f"Подсказка: {plan.get('composer_hint')}\n\n"
        f"{profile_addon}\n\n{schedule_addon}\n"
        f"Недавние слова участника:\n{format_dated_history(history, users_only=True)}\n\n"
        f"История касаний (не источник новых фактов):\n{format_dated_history(history)}\n"
    )
    if retrieved:
        user_block += f"\nМатериалы:\n{retrieved[:6000]}"

    verification_context = "\n\n".join(
        p for p in (profile_addon, schedule_addon, plan.get("composer_hint") if trusted_links else "", retrieved) if p
    )
    allowed_links = list(
        dict.fromkeys(
            extract_allowed_links_from_context(retrieved)
            + list(trusted_links or [])
            + await fetch_schedule_allowed_links(user_storage)
        )
    )

    async def _generate(extra: str = "") -> Optional[str]:
        resp = await llm_client.chat.completions.create(
            model=CHAT_MODEL,
            messages=[
                {"role": "system", "content": prepend_datetime_context(PROACTIVE_COMPOSE_SYSTEM + (extra or ""))},
                {"role": "user", "content": user_block},
            ],
            temperature=0.65,
            max_tokens=1000,
            extra_body={"thinking": {"type": "disabled"}},
        )
        await _log_llm(user_storage, user_id, "proactive_compose", resp,
                       getattr(resp.choices[0], "finish_reason", None))
        if getattr(resp.choices[0], "finish_reason", None) == "length":
            return None
        return resp.choices[0].message.content

    if config.MEMBER_AGENT_VERIFIER_ENABLED:
        draft = await run_with_verifier_retries(
            generate=_generate,
            verify_kwargs={
                "client": llm_client,
                "user_message": plan.get("composer_hint") or "проактив",
                "verification_context": verification_context,
                "allowed_links": allowed_links,
                "user_id": user_id,
                "user_storage": user_storage,
            },
            max_retries=config.MEMBER_AGENT_VERIFIER_MAX_RETRIES,
            fallback="",
            user_id=user_id,
        )
    else:
        draft = await _generate()
    if repeats_recent_message(draft or "", history):
        logger.info("proactive duplicate uid=%s — skip", user_id)
        return None
    return (draft or "").strip() or None


def _wrote_today_msk(last_dm_at: Any, today_msk_date) -> bool:
    if last_dm_at is None:
        return False
    if isinstance(last_dm_at, datetime):
        dm = last_dm_at
        if dm.tzinfo is None:
            dm = dm.replace(tzinfo=MSK)
        return dm.astimezone(MSK).date() == today_msk_date
    return False


async def run_proactive_batch(
    *,
    user_storage,
    bot,
    llm_client: AsyncOpenAI,
    rag_stack: Optional["RagStack"],
    today_msk_date,
    max_users: int,
) -> int:
    """Обрабатывает до max_users кандидатов. Возвращает число отправленных."""
    from bot.services.club_first_week_steps import resolve_due_step

    await user_storage.close_expired_first_weeks()
    await user_storage.close_first_weeks_without_access()
    try:
        await collapse_duplicate_schedule_events(user_storage)
    except Exception as e:
        logger.warning("proactive schedule collapse: %s", e)

    candidates = await user_storage.list_proactive_candidates(
        limit=max_users * 3,
    )
    sent = 0
    slug = f"proactive_{today_msk_date.isoformat()}"

    anchors_cache: Optional[list] = None
    topic_cache: Optional[str] = None

    async def _anchors() -> list:
        nonlocal anchors_cache
        if anchors_cache is None:
            from bot.services.club_group_anchors import fetch_recent_group_anchors

            anchors_cache = await fetch_recent_group_anchors(
                user_storage.pool,
                club_group_id=int(config.CLUB_GROUP_ID or 0),
                exclude_topic_id=int(config.CLUB_DIGEST_TOPIC_ID or 0),
            )
        return anchors_cache

    async def _topic() -> str:
        nonlocal topic_cache
        if topic_cache is None:
            from bot.services.club_group_anchors import fetch_recent_group_topic_snippet

            topic_cache = await fetch_recent_group_topic_snippet(
                user_storage.pool,
                club_group_id=int(config.CLUB_GROUP_ID or 0),
                exclude_topic_id=int(config.CLUB_DIGEST_TOPIC_ID or 0),
            )
        return topic_cache or ""

    for row in candidates:
        if sent >= max_users:
            break
        uid = int(row["user_id"])
        trusted_links = []

        first_week_open = bool(row.get("first_week_open"))
        fw = None
        if first_week_open:
            fw = {
                "user_id": uid,
                "step": row.get("fw_step") or 0,
                "msgs_group": row.get("fw_msgs_group") or 0,
                "started_at": row.get("fw_started_at"),
                "done_at": row.get("fw_done_at"),
                "ended_at": row.get("fw_ended_at"),
                "step4_variant": row.get("fw_step4_variant"),
            }

        due = resolve_due_step(fw) if fw and fw.get("started_at") else None
        # ЭФ-2: шаг 4 = приглашение на эфир; не дублируем, если скоро будет эфир
        if due and due.step == 4 and not due.skip_reason:
            from storage.db.club_schedule import INVITEABLE_CONTENT_TYPES

            now_msk = datetime.now(MSK)
            upcoming = await user_storage.list_club_schedule_events(
                from_at=now_msk,
                to_at=now_msk + timedelta(days=14),
                content_types=list(INVITEABLE_CONTENT_TYPES),
                limit=1,
            )
            if upcoming:
                due = None  # air_invite job закроет шаг 4
        if due and due.skip_reason:
            await user_storage.mark_first_week_step(uid, due.step)
            try:
                await user_storage.log_interaction(
                    user_id=uid,
                    event_category="first_week",
                    event_type="week1_step_skipped",
                    data={"step": due.step, "reason": due.skip_reason},
                    source="first_week",
                    outcome="success",
                )
            except Exception:
                pass
            if due.step >= 6:
                await user_storage.end_club_first_week(uid, reason="completed_steps")
            continue

        if due and due.channel == "dm" and due.composer_hint:
            hint = due.composer_hint
            if due.step in (2, 3, 5):
                from bot.services.club_group_anchors import format_anchors_for_hint

                trusted_links = await _anchors()
                hint = f"{hint}\n\n{format_anchors_for_hint(trusted_links)}"
            if due.step == 5:
                topic = await _topic()
                if topic:
                    hint = f"{hint}\n\nТема обсуждения в группе:\n{topic}"
            plan = {
                "should_send": True,
                "goal": "first_week",
                "reason": f"first_week_step_{due.step}",
                "composer_hint": hint,
            }
        elif first_week_open and due is None:
            # неделя открыта, шаг ещё не созрел — не зовём обычный planner
            continue
        else:
            plan = None

        if (
            await user_storage.get_proactive_sent_count_today(uid, today=today_msk_date)
            >= config.CLUB_OUTREACH_DAILY_LIMIT
        ):
            continue
        if _wrote_today_msk(row.get("last_dm_at"), today_msk_date):
            continue

        profile = await user_storage.get_member_profile(uid)
        if not await user_storage.proactive_slot_available(uid, profile=profile):
            continue

        decision = await decide_club_outreach(
            user_storage, uid, kind="first_week" if plan else "proactive",
        )
        if not decision.allow:
            continue
        if not await user_storage.try_claim_subscription_outreach(uid, slug, today_msk_date):
            continue

        schedule_addon = await fetch_schedule_for_prompt(user_storage)
        days_left = row.get("days_to_expiry")
        if days_left is not None:
            try:
                days_left = int(days_left)
            except (TypeError, ValueError):
                days_left = None

        if plan is None:
            plan = await plan_proactive_for_user(
                llm_client,
                user_storage,
                uid,
                profile=profile,
                schedule_addon=schedule_addon,
                days_to_expiry=days_left,
            )
        if not plan.get("should_send"):
            logger.info(
                "proactive skip uid=%s reason=%s",
                uid,
                plan.get("reason"),
            )
            continue

        body = await compose_proactive_message(
            user_storage=user_storage,
            llm_client=llm_client,
            rag_stack=rag_stack,
            user_id=uid,
            plan=plan,
            schedule_addon=schedule_addon,
            profile=profile,
            trusted_links=trusted_links,
        )
        if not body:
            await user_storage.release_subscription_outreach(
                uid, slug, today_msk_date
            )
            continue

        try:
            from bot.utils.user_ui import with_main_menu

            await bot.send_message(
                uid,
                body,
                parse_mode=ParseMode.HTML,
                reply_markup=with_main_menu([]),
            )
            await after_member_agent_reply(user_storage, uid, body)
            await user_storage.record_proactive_sent(
                uid,
                goal=str(plan.get("goal") or ""),
                reason=str(plan.get("reason") or ""),
            )
            await user_storage.increment_proactive_sent_today(uid)
            if due and due.channel == "dm":
                await user_storage.mark_first_week_step(uid, due.step)
                try:
                    await user_storage.log_interaction(
                        user_id=uid,
                        event_category="first_week",
                        event_type="week1_step_sent",
                        data={"step": due.step, "channel": "dm"},
                        source="first_week",
                        outcome="success",
                    )
                except Exception:
                    pass
                if due.step == 3:
                    try:
                        await user_storage.touch_outreach_dm_sent(uid, kind="digest")
                        await user_storage.log_interaction(
                            user_id=uid,
                            event_category="first_week",
                            event_type="digest_sent",
                            data={"via": "first_week_step3"},
                            source="first_week",
                            outcome="success",
                        )
                    except Exception:
                        pass
                if due.step >= 6:
                    await user_storage.end_club_first_week(uid, reason="step6_sent")
            sent += 1
            logger.info(
                "proactive sent uid=%s goal=%s",
                uid,
                plan.get("goal"),
            )
        except TelegramForbiddenError:
            await user_storage.deactivate_user(uid)
        except Exception as e:
            logger.error("proactive send uid=%s: %s", uid, e)

    return sent
