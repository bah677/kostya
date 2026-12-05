"""ЭФ-1: материализация повторов + сторож горизонта + связность."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from bot.utils.admin_channel import send_admin_html_message
from config import config

logger = logging.getLogger(__name__)
MSK = ZoneInfo("Europe/Moscow")

_HORIZON_KEY = "horizon_watch"
_COHERENCE_KEY = "coherence_watch"
_EXPAND_DAYS = 14


async def expand_recurrence_templates(user_storage) -> int:
    """Создаёт экземпляры daily/weekly на горизонт _EXPAND_DAYS."""
    async with user_storage.schedule_transaction() as tx:
        return await tx.expand_series(through=datetime.now(MSK).date() + timedelta(days=_EXPAND_DAYS))


async def run_horizon_watch(user_storage, bot) -> Optional[str]:
    """Если в ближайшие 7 дней покрыто < 3 дней — спросить админов."""
    today = datetime.now(MSK).date()
    covered = await user_storage.count_schedule_covered_days(from_day=today, days=7)
    if covered >= 3:
        return None

    state = await user_storage.get_schedule_ops_state(_HORIZON_KEY)
    last_iso = state.get("last_alert_at")
    if last_iso:
        try:
            last = datetime.fromisoformat(str(last_iso))
            if last.tzinfo is None:
                last = last.replace(tzinfo=MSK)
            if datetime.now(MSK) - last.astimezone(MSK) < timedelta(hours=48):
                return None
        except ValueError:
            pass

    max_d = await user_storage.max_future_schedule_date()
    until_s = max_d.strftime("%d %B").replace(
        "January", "января"
    ) if False else (max_d.strftime("%d.%m.%Y") if max_d else "скоро")
    # простой формат даты без локали
    text = (
        f"⚠️ Расписание кончается {until_s}.\n"
        f"В ближайшие 7 дней покрыто только <b>{covered}</b> дн. (нужно ≥ 3).\n\n"
        "Что дальше? Напишите обычными словами."
    )
    topic_id = config.CLUB_SCHEDULE_ADMIN_TOPIC_ID
    ok = await send_admin_html_message(
        bot,
        text,
        thread_id=topic_id if topic_id and topic_id > 0 else None,
    )
    # дубль в админ-чат без топика — тот же канал; если есть ADMIN_CHANNEL — уже там
    await user_storage.set_schedule_ops_state(
        _HORIZON_KEY,
        {
            "last_alert_at": datetime.now(MSK).isoformat(),
            "covered": covered,
            "max_date": str(max_d) if max_d else None,
        },
    )
    await user_storage.log_interaction(
        user_id=0,
        event_category="schedule",
        event_type="schedule_gap_detected",
        data={"covered_days": covered, "kind": "horizon"},
        source="schedule_ops",
        outcome="success",
    )
    return text if ok else None


async def run_coherence_watch(user_storage, bot) -> Optional[str]:
    """Много упоминаний эфира в группе, а air/qa в БД нет."""
    gid = int(config.CLUB_GROUP_ID or 0)
    if not gid:
        return None
    now = datetime.now(MSK)
    since = now - timedelta(days=7)
    mentions = await user_storage.count_group_air_mentions(
        club_group_id=gid, since=since
    )
    if mentions <= 10:
        return None
    air_n = await user_storage.count_inviteable_events_in_range(
        from_at=since, to_at=now + timedelta(days=1)
    )
    # «за тот же период» — события air/qa за 7 дней (прошлые+сегодня)
    if air_n > 0:
        return None

    state = await user_storage.get_schedule_ops_state(_COHERENCE_KEY)
    last_iso = state.get("last_alert_at")
    if last_iso:
        try:
            last = datetime.fromisoformat(str(last_iso))
            if last.tzinfo is None:
                last = last.replace(tzinfo=MSK)
            if now - last.astimezone(MSK) < timedelta(hours=48):
                return None
        except ValueError:
            pass

    text = (
        f"⚠️ В группе за 7 дней эфиры упоминали <b>{mentions}</b> раз, "
        "а в расписании за это время нет событий типа air/qa/…\n\n"
        "Добавьте эфир обычными словами в топик «Расписание»."
    )
    topic_id = config.CLUB_SCHEDULE_ADMIN_TOPIC_ID
    await send_admin_html_message(
        bot,
        text,
        thread_id=topic_id if topic_id and topic_id > 0 else None,
    )
    await user_storage.set_schedule_ops_state(
        _COHERENCE_KEY,
        {"last_alert_at": now.isoformat(), "mentions": mentions},
    )
    await user_storage.log_interaction(
        user_id=0,
        event_category="schedule",
        event_type="schedule_gap_detected",
        data={"mentions": mentions, "kind": "coherence"},
        source="schedule_ops",
        outcome="success",
    )
    return text
