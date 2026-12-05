"""ЭФ-2: личные приглашения и напоминания на эфиры (не prayer)."""

from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from bot.utils.telegram_send import call_with_flood_retry

from bot.services.club_engagement_policy import decide_club_outreach
from bot.services.club_schedule_match import aware_msk
from bot.texts import ru_club_schedule as sch_txt
from config import config
from storage.db.club_schedule import INVITEABLE_CONTENT_TYPES

logger = logging.getLogger(__name__)
MSK = ZoneInfo("Europe/Moscow")

# Окно «за сутки»: событие через 23–25 часов
_INVITE_HOURS_MIN = 23.0
_INVITE_HOURS_MAX = 25.0
# Окно «за час»: 50–70 минут
_REMIND_MINUTES_MIN = 50.0
_REMIND_MINUTES_MAX = 70.0


def _aware(dt: datetime) -> datetime:
    return aware_msk(dt)


def _when_label(dt: datetime) -> str:
    return _aware(dt).strftime("%d.%m.%Y в %H:%M")


def _same_clock(a: datetime, b: datetime) -> bool:
    aa = _aware(a).replace(second=0, microsecond=0)
    bb = _aware(b).replace(second=0, microsecond=0)
    return aa == bb


def format_air_moved_html(row: Dict[str, Any], new_starts: datetime) -> str:
    title = html.escape((row.get("title") or "Встреча").strip())
    old = row.get("told_starts_at") or row.get("starts_at")
    return sch_txt.AIR_SCHEDULE_MOVED.format(
        title=title,
        old_when=_when_label(old),
        new_when=_when_label(new_starts),
    )


def format_air_cancelled_html(row: Dict[str, Any]) -> str:
    title = html.escape((row.get("title") or "Встреча").strip())
    old = row.get("told_starts_at") or row.get("starts_at")
    return sch_txt.AIR_SCHEDULE_CANCELLED.format(
        title=title,
        old_when=_when_label(old),
    )


def format_air_invite_html(event: Dict[str, Any]) -> str:
    title = html.escape((event.get("title") or "Эфир").strip())
    ctype = sch_txt.CONTENT_TYPE_LABEL.get(
        event.get("content_type") or "other", "событие"
    )
    starts = _aware(event["starts_at"])
    when = starts.strftime("%d.%m.%Y в %H:%M")
    return (
        f"🎙 <b>Приглашение: {html.escape(ctype)}</b>\n\n"
        f"{title}\n\n"
        f"📅 <b>{when}</b> (МСК)\n\n"
        "Будет тепло и по делу — загляни, если получится. "
        "Если не выйдет — ничего страшного, запись потом тоже можно будет найти."
    )


def format_air_reminder_html(event: Dict[str, Any]) -> str:
    title = html.escape((event.get("title") or "Эфир").strip())
    starts = _aware(event["starts_at"])
    when = starts.strftime("%H:%M")
    return (
        f"⏰ <b>Через час</b>\n\n"
        f"{title}\n"
        f"Начало в <b>{when}</b> МСК.\n\n"
        "Если есть возможность — загляни."
    )


async def pick_invite_event_today(
    user_storage, *, now: Optional[datetime] = None
) -> Optional[Dict[str, Any]]:
    """Ближайшее приглашаемое событие в окне ~24ч; если несколько — только оно."""
    now = _aware(now or datetime.now(MSK))
    lo = now + timedelta(hours=_INVITE_HOURS_MIN)
    hi = now + timedelta(hours=_INVITE_HOURS_MAX)
    events = await user_storage.list_club_schedule_events(
        from_at=lo,
        to_at=hi,
        content_types=list(INVITEABLE_CONTENT_TYPES),
        limit=20,
    )
    return events[0] if events else None


async def pick_reminder_events(
    user_storage, *, now: Optional[datetime] = None
) -> List[Dict[str, Any]]:
    now = _aware(now or datetime.now(MSK))
    lo = now + timedelta(minutes=_REMIND_MINUTES_MIN)
    hi = now + timedelta(minutes=_REMIND_MINUTES_MAX)
    return await user_storage.list_club_schedule_events(
        from_at=lo,
        to_at=hi,
        content_types=list(INVITEABLE_CONTENT_TYPES),
        limit=10,
    )


async def _maybe_complete_first_week_step4(user_storage, user_id: int) -> None:
    fw = await user_storage.get_club_first_week(user_id)
    if not fw or fw.get("ended_at"):
        return
    # step в таблице = последний выполненный; шаг 4 — следующий при step==3
    if int(fw.get("step") or 0) != 3:
        return
    try:
        await user_storage.mark_first_week_step(user_id, 4)
        await user_storage.log_interaction(
            user_id=user_id,
            event_category="first_week",
            event_type="step_done",
            data={"step": 4, "via": "air_invite"},
            source="air_invite",
            outcome="success",
        )
    except Exception as e:
        logger.warning("first_week step4 via air uid=%s: %s", user_id, e)


async def _successor_for_cancelled(user_storage, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    starts = _aware(row["starts_at"])
    day_start = starts.replace(hour=0, minute=0, second=0, microsecond=0)
    events = await user_storage.list_club_schedule_events(
        from_at=day_start,
        to_at=day_start + timedelta(days=1),
        content_types=[row.get("content_type") or "other"],
        limit=20,
    )
    told = _aware(row["told_starts_at"]) if row.get("told_starts_at") else starts
    for ev in events:
        if (
            ev["id"] != row["event_id"]
            and _same_clock(ev["starts_at"], told)
            and ev["title"].strip().casefold() == row["title"].strip().casefold()
        ):
            return ev
    return None


async def _deliver_air_message(storage, bot, uid, body, event_id, kind, *, previous=None):
    try:
        await call_with_flood_retry(
            lambda: bot.send_message(
                uid, body, parse_mode=ParseMode.HTML, disable_web_page_preview=True
            )
        )
    except Exception as exc:
        status = (
            "failed" if isinstance(exc, (TelegramBadRequest, TelegramForbiddenError)) else "retry"
        )
        await storage.finish_air_send(event_id, uid, kind, status=status, corrects_send_id=previous)
        raise
    await storage.finish_air_send(event_id, uid, kind, status="sent", corrects_send_id=previous)


async def run_schedule_revision_notices(user_storage, bot) -> Dict[str, int]:
    """Если после приглашения время сменили или встречу сняли — поправить тех, кому уже написали."""
    now = datetime.now(MSK)
    rows = await user_storage.list_air_invites_out_of_date(now=now)
    sent = skipped = failed = 0
    for row in rows:
        uid = int(row["user_id"])
        event_id = int(row["event_id"])
        successor = None
        if row.get("is_cancelled"):
            successor = await _successor_for_cancelled(user_storage, row)
        if row.get("is_cancelled") and successor is None:
            kind = "cancel_notice"
            announced = _aware(row["starts_at"])
            body = format_air_cancelled_html(row)
            new_event_id = None
            quiet = False
        else:
            kind = "correction"
            new_starts = successor["starts_at"] if successor else row["starts_at"]
            announced = _aware(new_starts)
            body = format_air_moved_html(row, new_starts)
            new_event_id = int(successor["id"]) if successor else None
            told = row.get("told_starts_at") or row.get("starts_at")
            quiet = _same_clock(told, new_starts)
        if quiet:
            kind = "cancel_notice"
        previous = row.get("corrects_send_id")
        if not await user_storage.try_claim_air_send(
            event_id=event_id,
            user_id=uid,
            kind=kind, corrects_send_id=previous, pending=not quiet,
            announced_starts_at=announced,
        ):
            skipped += 1
            continue
        if quiet:
            if new_event_id is not None:
                await user_storage.try_claim_air_send(
                    event_id=new_event_id,
                    user_id=uid,
                    kind="invite",
                    announced_starts_at=announced,
                )
            skipped += 1
            continue
        try:
            await _deliver_air_message(user_storage, bot, uid, body, event_id, kind, previous=previous)
            sent += 1
            if new_event_id is not None:
                await user_storage.try_claim_air_send(
                    event_id=new_event_id,
                    user_id=uid,
                    kind="invite",
                    announced_starts_at=announced,
                )
            await user_storage.log_interaction(
                user_id=uid,
                event_category="air",
                event_type="air_schedule_revised",
                data={
                    "event_id": event_id,
                    "kind": kind,
                    "successor_id": new_event_id,
                },
                source="air_invite",
                outcome="success",
            )
        except Exception as e:
            failed += 1
            logger.warning("air revision uid=%s event=%s: %s", uid, event_id, e)
    if sent or failed:
        logger.info("air revisions sent=%s skip=%s fail=%s", sent, skipped, failed)
    return {"sent": sent, "skipped": skipped, "failed": failed}


async def _refresh_schedule_before_air(user_storage, bot) -> None:
    from bot.services.club_schedule_service import collapse_duplicate_schedule_events

    try:
        await collapse_duplicate_schedule_events(user_storage)
    except Exception as e:
        logger.warning("schedule collapse before air: %s", e)
    try:
        await run_schedule_revision_notices(user_storage, bot)
    except Exception as e:
        logger.warning("schedule revision notices: %s", e)


async def run_air_invite_batch(
    user_storage,
    bot,
    *,
    api_key: str = "",
) -> Dict[str, int]:
    """Рассылка приглашений за ~сутки до эфира."""
    if not getattr(config, "CLUB_AIR_INVITE_ENABLED", True):
        return {"sent": 0, "skipped": 0, "failed": 0}

    await _refresh_schedule_before_air(user_storage, bot)
    event = await pick_invite_event_today(user_storage)
    if not event:
        return {"sent": 0, "skipped": 0, "failed": 0, "no_event": 1}

    event_id = int(event["id"])
    html_body = format_air_invite_html(event)
    recipients = await user_storage.list_user_ids_with_active_license()
    now = datetime.now(MSK)
    since_dm = now - timedelta(hours=24)
    sent = skipped = failed = 0

    await user_storage.log_interaction(
        user_id=0,
        event_category="air",
        event_type="air_invite_batch_start",
        data={"event_id": event_id, "recipients": len(recipients)},
        source="air_invite",
        outcome="success",
    )

    for uid in recipients:
        # не писать тем, кто писал боту за сутки
        if await user_storage.user_wrote_bot_since(uid, since=since_dm):
            skipped += 1
            continue

        decision = await decide_club_outreach(
            user_storage, uid, kind="air_invite", api_key=api_key
        )
        if not decision.allow:
            skipped += 1
            continue

        if not await user_storage.try_claim_air_send(
            event_id=event_id,
            user_id=uid,
            kind="invite", pending=True,
            announced_starts_at=_aware(event["starts_at"]),
        ):
            skipped += 1
            continue

        try:
            await _deliver_air_message(user_storage, bot, uid, html_body, event_id, "invite")
            sent += 1
            await user_storage.increment_proactive_sent_today(uid)
            await _maybe_complete_first_week_step4(user_storage, uid)
            await user_storage.log_interaction(
                user_id=uid,
                event_category="air",
                event_type="air_invite_sent",
                data={"event_id": event_id},
                source="air_invite",
                outcome="success",
            )
        except Exception as e:
            failed += 1
            logger.warning("air invite send uid=%s: %s", uid, e)

    logger.info(
        "air invite event=%s sent=%s skip=%s fail=%s",
        event_id,
        sent,
        skipped,
        failed,
    )
    return {"sent": sent, "skipped": skipped, "failed": failed, "event_id": event_id}


async def run_air_reminder_batch(
    user_storage,
    bot,
    *,
    api_key: str = "",
) -> Dict[str, int]:
    """Напоминание за час: тем, кто получил приглашение (без трека «открыл»)."""
    if not getattr(config, "CLUB_AIR_INVITE_ENABLED", True):
        return {"sent": 0, "skipped": 0, "failed": 0}

    await _refresh_schedule_before_air(user_storage, bot)
    events = await pick_reminder_events(user_storage)
    total = {"sent": 0, "skipped": 0, "failed": 0}
    if not events:
        return total

    # если в окне несколько — только ближайшее
    event = events[0]
    event_id = int(event["id"])
    html_body = format_air_reminder_html(event)
    invitees = await user_storage.list_air_invite_recipients(event_id, kind="invite")
    if not invitees:
        # fallback: активные с лицензией, писавшие в группу 3 дня
        gid = int(config.CLUB_GROUP_ID or 0)
        since = datetime.now(MSK) - timedelta(days=3)
        invitees = []
        for uid in await user_storage.list_user_ids_with_active_license():
            if gid and await user_storage.user_wrote_group_since(
                uid, club_group_id=gid, since=since
            ):
                invitees.append(uid)

    revision_since = datetime.now(MSK) - timedelta(minutes=10)
    for uid in invitees:
        if await user_storage.user_has_recent_air_revision(
            event_id=event_id, user_id=uid, since=revision_since
        ):
            total["skipped"] += 1
            continue
        decision = await decide_club_outreach(
            user_storage, uid, kind="air_reminder", api_key=api_key
        )
        if not decision.allow:
            total["skipped"] += 1
            continue
        if not await user_storage.try_claim_air_send(
            event_id=event_id,
            user_id=uid,
            kind="reminder", pending=True,
            announced_starts_at=_aware(event["starts_at"]),
        ):
            total["skipped"] += 1
            continue
        try:
            await _deliver_air_message(user_storage, bot, uid, html_body, event_id, "reminder")
            total["sent"] += 1
            await user_storage.increment_proactive_sent_today(uid)
            await user_storage.log_interaction(
                user_id=uid,
                event_category="air",
                event_type="air_reminder_sent",
                data={"event_id": event_id},
                source="air_invite",
                outcome="success",
            )
        except Exception as e:
            total["failed"] += 1
            logger.warning("air reminder uid=%s: %s", uid, e)

    logger.info("air reminder event=%s %s", event_id, total)
    return total
