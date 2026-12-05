"""Политика клубных проактивных рассылок в личку."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

from bot.services.llm_call_logger import logged_deepseek_chat
from bot.services.llm_request_kinds import CLUB_OUTREACH_POLICY
from bot.services.member_outreach_context import aware_msk, format_dated_history
from bot.followup_segments import texts_indicate_sensitive
from bot.texts.prompts.club_outreach_policy import OUTREACH_POLICY_SYSTEM
from config import config

logger = logging.getLogger(__name__)
MSK = ZoneInfo("Europe/Moscow")

_EXPLICIT_REFUSAL = re.compile(
    r"(?i)(?:^|\s)(?:стоп|хватит|не\s+пиш(?:и|ите)|отстан(?:ь|ьте)|"
    r"не\s+мешай|не\s+надо\s+рассыл|отпис|не\s+интерес).*(?:$|\s|!|\.)"
    r"|(?:не\s+присылай|задолбал|спам)|^\s*стоп[.!?\s]*$"
)


@dataclass(frozen=True)
class OutreachDecision:
    allow: bool
    reason: str
    scripture_this_slot: bool = True


def _explicit_refusal(text: str) -> bool:
    return bool(_EXPLICIT_REFUSAL.search(text or ""))


def _recent_user_texts(messages: list[Dict[str, Any]]) -> str:
    lines = []
    for m in messages:
        if (m.get("role") or "") != "user":
            continue
        t = (m.get("content") or "").strip()
        if t:
            lines.append(t[:500])
    return "\n---\n".join(lines[-5:])


async def decide_club_outreach(
    user_storage,
    user_id: int,
    *,
    kind: str,
    slot_hour: Optional[int] = None,
    api_key: str = "",
) -> OutreachDecision:
    """
    kind: digest | scripture | air_invite | air_reminder | air_recording
    Приоритет касаний: renewal (отдельный пайплайн) > first_week >
    air_invite/reminder > scripture/digest.
    """
    # ЭФ-4: стих дня — раскат на всех с holdout, не пилот
    if kind == "scripture" and getattr(config, "CLUB_SCRIPTURE_DM_FULL_ROLLOUT", True):
        if _scripture_holdout(user_id):
            return OutreachDecision(False, "scripture_holdout")
    elif config.CLUB_OUTREACH_DM_PILOT_ONLY and kind in ("digest", "scripture"):
        pilot_ids = await user_storage.list_pilot_outreach_user_ids()
        if user_id not in pilot_ids:
            return OutreachDecision(False, "not_in_pilot")

    is_admin = await user_storage.is_telegram_admin_id(user_id)
    editorial = kind in ("digest", "scripture", "proactive")
    if is_admin and kind in ("digest", "scripture", "proactive", "first_week"):
        return OutreachDecision(False, "admin_no_unsolicited_dm")
    if not is_admin and not await user_storage.user_has_active_license(user_id):
        return OutreachDecision(False, "no_active_license")

    user = await user_storage.get_user(user_id)
    if not user or user.get("is_active") is False or user.get("bot_blocked_at") or user.get("is_banned"):
        return OutreachDecision(False, "unreachable_user")

    state = await user_storage.get_outreach_state(user_id) or {}
    paused = state.get("outreach_paused_until")
    if paused and isinstance(paused, datetime):
        if paused.tzinfo is None:
            paused = paused.replace(tzinfo=MSK)
        if paused > datetime.now(MSK):
            return OutreachDecision(False, "paused")

    sent_today = await user_storage.get_proactive_sent_count_today(user_id)
    if sent_today >= config.CLUB_OUTREACH_DAILY_LIMIT:
        return OutreachDecision(False, f"daily_limit_{sent_today}")

    # приоритет: не слать стих/дайджест, если сегодня уже ушло приглашение на эфир
    # или если человек в открытой первой неделе на шагах 2–3 (ещё не дошёл до эфира)
    if kind in ("scripture", "digest"):
        today = datetime.now(MSK).date()
        if await user_storage.user_got_air_invite_today(user_id, day=today):
            return OutreachDecision(False, "air_invite_priority")
        fw = await user_storage.get_club_first_week(user_id)
        if fw and not fw.get("ended_at"):
            step = int(fw.get("step") or 0)
            if step < 4:
                return OutreachDecision(False, "first_week_priority")

    if kind == "air_invite":
        fw = await user_storage.get_club_first_week(user_id)
        if fw and not fw.get("ended_at"):
            step = int(fw.get("step") or 0)
            # шаги 2–3 важнее эфира; шаг 4 = сам эфир
            if step < 3:
                return OutreachDecision(False, "first_week_before_air")

    # Read user messages independently: daily bot output used to hide refusals.
    try:
        recent = await user_storage.get_member_outreach_history(user_id)
    except Exception:
        logger.exception("outreach history unavailable uid=%s", user_id)
        return OutreachDecision(False, "history_unavailable")
    user_blob = _recent_user_texts(recent)
    for line in user_blob.split("\n---\n"):
        if _explicit_refusal(line):
            until = datetime.now(MSK) + timedelta(days=30)
            await user_storage.set_outreach_paused(
                user_id, until, bump_complaint=True
            )
            return OutreachDecision(False, "explicit_refusal")

    if texts_indicate_sensitive([user_blob]):
        return OutreachDecision(False, "sensitive_context")

    if editorial:
        try:
            activity = await user_storage.get_member_outreach_activity(user_id)
        except Exception:
            logger.exception("outreach activity unavailable uid=%s", user_id)
            return OutreachDecision(False, "activity_unavailable")
        if int(activity.get("unanswered") or 0) >= 2:
            return OutreachDecision(False, "two_unanswered_in_14d")
        last_sent = aware_msk(activity.get("last_sent_at"))
        if last_sent and datetime.now(MSK) - last_sent < timedelta(hours=48):
            return OutreachDecision(False, "editorial_cooldown_48h")

    profile = await user_storage.get_member_profile(user_id)
    suppression = int(state.get("suppression_level") or 0)

    if kind == "scripture":
        scripture_ok = _adaptive_scripture_slot(
            profile, suppression, slot_hour=slot_hour
        )
        if not scripture_ok:
            return OutreachDecision(False, "adaptive_skip_scripture", scripture_this_slot=False)

    # air_* — без LLM-политики (жёсткие правила ТЗ)
    if kind.startswith("air_"):
        return OutreachDecision(True, "air_allow")

    key = (api_key or config.DEEPSEEK_API_KEY or "").strip()
    if not (key or config.OPENAI_API_KEY):
        return OutreachDecision(False, "no_llm_policy")

    user_block = (
        f"Тип рассылки: {kind}\n"
        f"Слот (час МСК): {slot_hour if slot_hour is not None else '—'}\n"
        f"Уже отправлено проактивных сегодня: {sent_today}\n"
        f"Suppression level: {suppression}\n"
        f"Последняя активность в группе: {profile.get('last_group_activity_at') if profile else '—'}\n"
        f"Последняя активность в личке: {profile.get('last_dm_at') if profile else '—'}\n\n"
        f"Недавние слова участника:\n{format_dated_history(recent, users_only=True)}\n\n"
        f"Недавние реплики и исходящие (с датами):\n{format_dated_history(recent)}"
    )
    raw, _ = await logged_deepseek_chat(
        user_storage,
        user_id=user_id,
        request_kind=CLUB_OUTREACH_POLICY,
        api_key=key,
        system=OUTREACH_POLICY_SYSTEM,
        user=user_block,
        temperature=0.2,
        max_tokens=200,
        thinking="disabled",
        timeout_sec=45.0,
    )
    if not raw:
        return OutreachDecision(False, "policy_unavailable")

    try:
        data = json.loads(raw.strip().strip("`").replace("```json", "").replace("```", ""))
        if not isinstance(data, dict) or type(data.get("allow")) is not bool:
            return OutreachDecision(False, "policy_invalid_allow")
        allow = data["allow"]
        reason = str(data.get("reason") or "")
        if not allow and data.get("pause_days"):
            days = min(60, max(1, int(data["pause_days"])))
            await user_storage.set_outreach_paused(
                user_id,
                datetime.now(MSK) + timedelta(days=days),
                bump_complaint=bool(data.get("complaint")),
            )
        return OutreachDecision(allow, reason or ("allow" if allow else "deny"))
    except (json.JSONDecodeError, TypeError, ValueError) as e:
        logger.debug("policy json parse uid=%s: %s raw=%s", user_id, e, raw[:200])
        if _explicit_refusal(raw):
            return OutreachDecision(False, "policy_text_refusal")
        return OutreachDecision(False, "policy_parse_failed")


def _scripture_holdout(user_id: int) -> bool:
    """ЭФ-4: holdout = crc32(user_id) % 5 == 0 (~20%)."""
    import zlib

    return zlib.crc32(str(int(user_id)).encode("utf-8")) % 5 == 0


def _adaptive_scripture_slot(
    profile: Optional[Dict[str, Any]],
    suppression: int,
    *,
    slot_hour: Optional[int],
) -> bool:
    """Адаптивная частота цитат по активности."""
    if suppression >= 3:
        return slot_hour in (12, 21)
    if suppression >= 1:
        return slot_hour in (9, 15, 21)

    last_group = profile.get("last_group_activity_at") if profile else None
    last_dm = profile.get("last_dm_at") if profile else None
    now = datetime.now(MSK)
    active_recently = False
    for ts in (last_group, last_dm):
        if isinstance(ts, datetime):
            t = ts if ts.tzinfo else ts.replace(tzinfo=MSK)
            if (now - t.astimezone(MSK)).days <= 3:
                active_recently = True
                break

    if active_recently:
        return slot_hour in (7, 12, 18)
    return slot_hour in (12,)
