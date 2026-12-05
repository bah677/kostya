"""Расписание клуба: применение, форматирование, промпт для агента."""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from bot.services.club_schedule_extractor import (
    extract_schedule_events_from_text,
    text_looks_like_schedule,
    schedule_topic_input_eligible,
)
from bot.services.club_schedule_match import (
    aware_msk,
    duplicate_cancel_plan,
    pick_supersede_target,
    _norm_title,
)
from bot.texts import ru_club_schedule as sch_txt
from config import config

logger = logging.getLogger(__name__)

MSK = ZoneInfo("Europe/Moscow")
MIN_AUTO_CONFIDENCE = 0.55
TOPIC_CORRECTION_MIN_CONFIDENCE = 0.5


@dataclass
class ScheduleApplyResult:
    applied: bool
    summary: str
    event_ids: List[int]


def build_telegram_message_link(chat_id: int, message_id: int) -> str:
    s = str(chat_id)
    if s.startswith("-100"):
        internal = s[4:]
    elif s.startswith("-"):
        internal = s[1:]
    else:
        internal = s
    return f"https://t.me/c/{internal}/{message_id}"


def _fmt_dt_msk(dt: Any) -> str:
    if isinstance(dt, datetime):
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=MSK)
        return dt.astimezone(MSK).strftime("%d.%m %H:%M")
    return str(dt)


def _type_label(content_type: str) -> str:
    return sch_txt.CONTENT_TYPE_LABEL.get(content_type or "other", "событие")


def _msk_day_bounds(dt: datetime) -> tuple:
    start = aware_msk(dt).replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


async def _load_day_events(user_storage, starts_at: datetime) -> List[Dict[str, Any]]:
    day_start, day_end = _msk_day_bounds(starts_at)
    return await user_storage.list_club_schedule_events(
        from_at=day_start,
        to_at=day_end,
        limit=40,
    )


class ScheduleConflict(ValueError):
    """The edit could not be matched without guessing."""


async def _extract_edit(storage, client, text, *, context_label, reply_text=""):
    from bot.services.club_schedule_local import parse_local_edits

    now = datetime.now(MSK)
    templates = [
        t
        for t in await storage.list_schedule_recurrence_templates()
        if not t.get("recurrence_until") or t["recurrence_until"] >= now.date()
    ]
    occurrences = await storage.list_club_schedule_events(
        from_at=now,
        to_at=now + timedelta(days=15),
        limit=500,
    )
    local = parse_local_edits(text, templates, occurrences, reply_text=reply_text, now=now)
    if local:
        return local, 1.0
    if not client:
        return [], 0.0
    return await extract_schedule_events_from_text(client,text,context_label=context_label)


async def _find_edit_target(storage, ev, reply_text):
    now = datetime.now(MSK)
    recurring = ev.recurrence != "none"
    if recurring:
        candidates = [
            r
            for r in await storage.list_schedule_recurrence_templates()
            if r["recurrence"] == ev.recurrence
            and (not r.get("recurrence_until") or r["recurrence_until"] >= ev.starts_at.date())
        ]
    else:
        origin = ev.previous_starts_at or ev.starts_at
        candidates = await storage.list_club_schedule_events(
            from_at=origin - timedelta(days=7),
            to_at=origin + timedelta(days=8),
            limit=500,
        )
        candidates = [
            r for r in candidates if aware_msk(r["starts_at"]) >= now - timedelta(hours=12)
        ]
    name = _norm_title(ev.previous_title or ev.title)
    matches = [r for r in candidates if _norm_title(r["title"]) == name]
    if not matches:
        # Match a distinctive complete title in the instruction or its local reply context.
        context = " " + _norm_title((ev.previous_title or ev.title) + " " + reply_text) + " "
        matches = [r for r in candidates if " " + _norm_title(r["title"]) + " " in context]
    if ev.previous_dow is not None:
        original = [r for r in matches if aware_msk(r["starts_at"]).weekday() == ev.previous_dow]
        if not original and recurring and ev.action == "move":
            original = [
                r
                for r in matches
                if aware_msk(r["starts_at"]).weekday() == ev.starts_at.weekday()
                and aware_msk(r["starts_at"]).time() == ev.starts_at.time()
            ]
        matches = original
    if not recurring and ev.previous_starts_at:
        matches = [r for r in matches if r["starts_at"] == ev.previous_starts_at]
    if not recurring and ev.action == "cancel" and not ev.previous_starts_at:
        matches = [r for r in matches if r["starts_at"] == ev.starts_at]
    if not recurring and len(matches) > 1 and ev.previous_dow is None and not ev.previous_starts_at:
        # The admin can disambiguate by providing the old date instead of guessing the week.
        raise ScheduleConflict("Уточните прежнюю дату эфира и новое время.")
    if len(matches) != 1:
        raise ScheduleConflict(f"Уточните название, прежний день и время встречи «{ev.title}».")
    return matches[0]


async def apply_extracted_events(user_storage, events, **source_fields) -> ScheduleApplyResult:
    try:
        async with user_storage.schedule_transaction() as tx:
            return await _apply_in_transaction(tx, events, **source_fields)
    except ScheduleConflict as exc:
        return ScheduleApplyResult(False, str(exc), [])


async def _apply_in_transaction(
    storage,
    events,
    *,
    source,
    source_admin_id=None,
    source_message_id=None,
    source_chat_id=None,
    group_message_link=None,
    raw_text=None,
    confidence=1.0,
    reply_text="",
):
    fields = dict(
        source=source,
        source_admin_id=source_admin_id,
        source_message_id=source_message_id,
        source_chat_id=source_chat_id,
        group_message_link=group_message_link,
        raw_text=raw_text,
        confidence=confidence,
    )
    ids, lines = [], []
    has_series = False
    prior_rows = (
        await storage.events_from_schedule_message(source_chat_id, source_message_id)
        if (source_chat_id and source_message_id)
        else []
    )
    for ev in events:
        recurring = ev.recurrence != "none"
        cancel = ev.action == "cancel" or ev.is_cancelled
        target = None
        prior = [
            r
            for r in prior_rows
            if r["recurrence"] == ev.recurrence and _norm_title(r["title"]) == _norm_title(ev.title)
        ]
        if (
            ev.action == "upsert"
            and len(prior) == 1
            and sum(1 for e in events if _norm_title(e.title) == _norm_title(ev.title)) == 1
        ):
            target = prior[0]
        elif ev.action == "move" or cancel:
            target = await _find_edit_target(storage, ev, reply_text)
        elif recurring:
            matches = [
                r
                for r in await storage.list_schedule_recurrence_templates()
                if r["title"].strip().casefold() == ev.title.strip().casefold()
                and r["recurrence"] == ev.recurrence
                and (not r["recurrence_until"] or r["recurrence_until"] >= ev.starts_at.date())
                and (ev.recurrence != "weekly" or r["recurrence_dow"] == ev.starts_at.weekday())
            ]
            if len(matches) > 1:
                raise ScheduleConflict(
                    "Нашёл несколько серий с этим названием. Уточните прежний день и время."
                )
            target = next(iter(matches), None)
        elif ev.action == "upsert" and not cancel:
            day_events = await _load_day_events(storage, ev.starts_at)
            same_name = [r for r in day_events if r["title"].casefold() == ev.title.casefold()]
            target = pick_supersede_target(
                same_name, starts_at=ev.starts_at, title=ev.title, content_type=ev.content_type
            )

        if (cancel or ev.action == "move") and not target:
            raise ScheduleConflict(f"Не нашёл исходную встречу «{ev.title}». Уточните старый день и время.")
        if target:
            eid = int(target["id"])
            if recurring:
                await storage.revise_template(target, ev, cancel=cancel)
            elif cancel:
                if not await storage.cancel_club_schedule_event(eid):
                    raise RuntimeError("cancel failed")
            elif target["starts_at"] != ev.starts_at or (ev.ends_at and ev.ends_at != target.get("ends_at")):
                duration = (
                    target["ends_at"] - target["starts_at"] if target.get("ends_at") else None
                )
                if not await storage.update_club_schedule_event(
                    eid,
                    starts_at=ev.starts_at,
                    ends_at=ev.ends_at or (ev.starts_at + duration if duration else None),
                    title=target["title"],
                    content_type=target["content_type"],
                    **fields,
                ):
                    raise RuntimeError("schedule update failed")
        else:
            eid = await storage.insert_club_schedule_event(
                starts_at=ev.starts_at,
                ends_at=ev.ends_at,
                title=ev.title,
                content_type=ev.content_type,
                recurrence=ev.recurrence,
                recurrence_dow=ev.recurrence_dow,
                **fields,
            )
            if not eid:
                raise RuntimeError("schedule insert failed")
        ids.append(eid)
        has_series |= recurring
        verb = "отмена" if cancel else "обновлено" if target else "добавлено"
        scope = {"weekly": "еженедельно", "daily": "ежедневно"}.get(ev.recurrence, "одна встреча")
        title = target["title"] if target else ev.title
        lines.append(f"{verb} ({scope}): {_fmt_dt_msk(ev.starts_at)} — {title}")
        if source_admin_id:
            await storage.log_interaction(
                user_id=source_admin_id,
                event_category="schedule",
                event_type="schedule_event_updated" if target else "schedule_event_created",
                data={"event_id": eid, "source": source, "action": ev.action},
                source="schedule_extract",
                outcome="success",
            )
    if has_series:
        from bot.services.club_schedule_ops import _EXPAND_DAYS

        await storage.expand_series(through=datetime.now(MSK).date() + timedelta(days=_EXPAND_DAYS))
    return ScheduleApplyResult(bool(ids), "\n".join(lines), ids)


def build_schedule_prompt_addon(events: List[Dict[str, Any]]) -> str:
    if not events:
        return (
            "=== РАСПИСАНИЕ КЛУБА (МСК, из БД) ===\n"
            "(на ближайшие дни событий в базе нет — не называй конкретное время эфиров; "
            "история переписки и прошлые напоминания тоже не источник времени; "
            "скажи следить за группой или уточнить у /support)\n"
            "=== КОНЕЦ РАСПИСАНИЯ ==="
        )

    lines = [
        "=== РАСПИСАНИЕ КЛУБА (МСК, из БД — единственный источник дат/времени) ===",
    ]
    for ev in events:
        link = (ev.get("group_message_link") or "").strip()
        link_part = f" | ссылка: {link}" if link else ""
        rec = (ev.get("recording_url") or "").strip()
        if rec:
            link_part += f" | запись: {rec}"
        elif (ev.get("content_type") or "") in (
            "air",
            "qa",
            "repentance",
            "other",
        ):
            ends = ev.get("ends_at") or ev.get("starts_at")
            if isinstance(ends, datetime):
                end_a = ends if ends.tzinfo else ends.replace(tzinfo=MSK)
                if end_a.astimezone(MSK) < datetime.now(MSK):
                    link_part += (
                        " | запись ещё готовится — скажи об этом прямо, "
                        "без отсылки в поддержку"
                    )
        lines.append(
            f"- {_fmt_dt_msk(ev.get('starts_at'))} — "
            f"{_type_label(ev.get('content_type', ''))}: "
            f"{ev.get('title', '')}{link_part}"
        )
    lines.append(
        "Это единственный источник дат и времени. "
        "История переписки, прошлые напоминания и фрагменты базы знаний "
        "могут быть старее: если там другой час — назови час только отсюда."
    )
    lines.append(
        "Если раньше сам называл другое время — коротко поправь: "
        "расписание обновили, теперь так. Не подтверждай час, которого нет в списке."
    )
    lines.append("=== КОНЕЦ РАСПИСАНИЯ ===")
    return "\n".join(lines)


async def collapse_duplicate_schedule_events(user_storage) -> int:
    async with user_storage.schedule_transaction() as tx:
        return await _collapse_in_transaction(tx)


async def _collapse_in_transaction(user_storage) -> int:
    """Снимает старые дубли одного слота, чтобы напоминания видели последний перенос."""
    now = datetime.now(MSK)
    events = await user_storage.list_club_schedule_events(
        from_at=now - timedelta(days=1),
        to_at=now + timedelta(days=14),
        limit=200,
    )
    plan = duplicate_cancel_plan(events)
    cancelled = 0
    for loser, keeper in plan:
        if await user_storage.cancel_club_schedule_event(int(loser["id"])):
            cancelled += 1
            await user_storage.log_interaction(
                user_id=0,
                event_category="schedule",
                event_type="schedule_duplicate_collapsed",
                data={
                    "cancelled_id": int(loser["id"]),
                    "kept_id": int(keeper["id"]),
                    "cancelled_starts_at": _fmt_dt_msk(loser.get("starts_at")),
                    "kept_starts_at": _fmt_dt_msk(keeper.get("starts_at")),
                },
                source="schedule_extract",
                outcome="success",
            )
    if cancelled:
        logger.info("schedule duplicates collapsed: %s", cancelled)
    return cancelled


async def fetch_schedule_for_prompt(user_storage, *, days: int = 7) -> str:
    events = await _fetch_schedule_events(user_storage, days=days)
    return build_schedule_prompt_addon(events)


async def fetch_schedule_allowed_links(user_storage, *, days: int = 7) -> List[str]:
    events = await _fetch_schedule_events(user_storage, days=days)
    out: List[str] = []
    for ev in events:
        link = (ev.get("group_message_link") or "").strip()
        if link and link not in out:
            out.append(link)
    return out


async def _fetch_schedule_events(user_storage, *, days: int = 7) -> List[Dict[str, Any]]:
    now = datetime.now(MSK)
    end = now + timedelta(days=days)
    future = await user_storage.list_club_schedule_events(
        from_at=now - timedelta(hours=1),
        to_at=end,
        limit=80,
    )
    # прошлые эфиры с записью / без — для ответа «где запись»
    past = await user_storage.list_club_schedule_events(
        from_at=now - timedelta(days=10),
        to_at=now,
        content_types=["air", "qa", "repentance", "other"],
        limit=30,
    )
    by_id: Dict[int, Dict[str, Any]] = {}
    for ev in past + future:
        by_id[int(ev["id"])] = ev
    return sorted(by_id.values(), key=lambda e: e.get("starts_at") or now)


async def format_schedule_topic_digest(
    user_storage,
    *,
    days: Optional[int] = None,
) -> str:
    """HTML для вечернего поста в топик «Расписание» админ-группы."""
    span = days if days is not None else config.CLUB_SCHEDULE_TOPIC_DIGEST_DAYS
    now = datetime.now(MSK)
    start = now - timedelta(hours=1)
    end = now + timedelta(days=span)
    events = await user_storage.list_club_schedule_events(from_at=start, to_at=end)

    lines = [
        sch_txt.SCHEDULE_TOPIC_DIGEST_HEADER.format(days=span),
        f"<i>Обновлено {now.strftime('%d.%m.%Y %H:%M')} МСК</i>",
        "",
        sch_txt.SCHEDULE_TOPIC_DIGEST_INTRO,
        "",
    ]
    if not events:
        lines.append(sch_txt.SCHEDULE_EMPTY)
    else:
        for ev in events:
            lines.append(
                f"• <b>{_fmt_dt_msk(ev.get('starts_at'))}</b> — "
                f"{html.escape(_type_label(ev.get('content_type', '')))}: "
                f"{html.escape(str(ev.get('title') or ''))}"
            )
    return "\n".join(lines)


async def format_schedule_admin_message(
    user_storage,
    *,
    mode: str = "week",
) -> str:
    now = datetime.now(MSK)
    if mode == "today":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        header = sch_txt.SCHEDULE_HEADER_TODAY
    elif mode == "raw":
        rows = await user_storage.list_recent_club_schedule_raw(limit=15)
        if not rows:
            return sch_txt.SCHEDULE_EMPTY
        lines = [sch_txt.SCHEDULE_HEADER_RAW, ""]
        for ev in rows:
            flag = " ❌" if ev.get("is_cancelled") else ""
            conf = ev.get("confidence")
            lines.append(
                f"• {_fmt_dt_msk(ev.get('starts_at'))} — "
                f"{html.escape(str(ev.get('title') or ''))} "
                f"({html.escape(str(ev.get('source') or ''))}, conf={conf}){flag}"
            )
        lines.append(sch_txt.SCHEDULE_FOOTER)
        return "\n".join(lines)
    else:
        start = now - timedelta(hours=1)
        end = now + timedelta(days=7)
        header = sch_txt.SCHEDULE_HEADER_WEEK

    events = await user_storage.list_club_schedule_events(
        from_at=start, to_at=end
    )
    if not events:
        return sch_txt.SCHEDULE_EMPTY + sch_txt.SCHEDULE_FOOTER

    lines = [header, ""]
    for ev in events:
        lines.append(
            f"• <b>{_fmt_dt_msk(ev.get('starts_at'))}</b> — "
            f"{html.escape(_type_label(ev.get('content_type', '')))}: "
            f"{html.escape(str(ev.get('title') or ''))}"
        )
    lines.append(sch_txt.SCHEDULE_FOOTER)
    return "\n".join(lines)


async def index_schedule_from_group_message(
    user_storage,
    llm_client,
    message,
) -> Optional[ScheduleApplyResult]:
    """Парсит пост админа в группе клуба и пишет в расписание."""
    if not message.from_user or message.from_user.is_bot:
        return None
    uid = message.from_user.id
    if not await user_storage.is_telegram_admin_id(uid):
        return None

    text = (message.text or message.caption or "").strip()
    if not text or len(text) < 10:
        return None
    if not text_looks_like_schedule(text):
        return None

    events, confidence = await _extract_edit(
        user_storage, llm_client, text, context_label="пост в группе клуба"
    )
    if confidence < MIN_AUTO_CONFIDENCE or not events:
        logger.info(
            "schedule group skip msg=%s conf=%.2f events=%s",
            message.message_id,
            confidence,
            len(events),
        )
        return None

    link = build_telegram_message_link(message.chat.id, message.message_id)
    return await apply_extracted_events(
        user_storage,
        events,
        source="group_message",
        source_admin_id=uid,
        source_message_id=message.message_id,
        source_chat_id=message.chat.id,
        group_message_link=link,
        raw_text=text[:4000],
        confidence=confidence,
    )


async def try_apply_schedule_from_admin_dm(
    user_storage,
    llm_client,
    admin_id: int,
    text: str,
) -> Optional[ScheduleApplyResult]:
    if not await user_storage.is_telegram_admin_id(admin_id):
        return None
    if not text_looks_like_schedule(text):
        return None

    events, confidence = await _extract_edit(
        user_storage, llm_client, text, context_label="правка расписания в личке"
    )
    if confidence < MIN_AUTO_CONFIDENCE or not events:
        return None

    return await apply_extracted_events(
        user_storage,
        events,
        source="admin_dm",
        source_admin_id=admin_id,
        raw_text=text[:4000],
        confidence=confidence,
    )


async def try_apply_schedule_from_admin_topic(
    user_storage,
    llm_client,
    *,
    author_id: int,
    text: str,
    chat_id: int,
    message_id: int,
    reply_text: str = "",
) -> Optional[ScheduleApplyResult]:
    """Правка расписания нативным текстом в топике админ-группы."""
    body = (text or "").strip()
    if len(body) < 5:
        return None
    if not reply_text and not schedule_topic_input_eligible(body):
        return None

    events, confidence = await _extract_edit(
        user_storage,
        llm_client,
        body,
        context_label="правка в топике расписания админ-группы",
        reply_text=reply_text,
    )
    if confidence < TOPIC_CORRECTION_MIN_CONFIDENCE or not events:
        logger.info(
            "schedule topic skip uid=%s conf=%.2f events=%s",
            author_id,
            confidence,
            len(events),
        )
        return None

    return await apply_extracted_events(
        user_storage,
        events,
        source="admin_topic",
        source_admin_id=author_id,
        source_message_id=message_id,
        source_chat_id=chat_id,
        raw_text=body[:4000], reply_text=reply_text,
        confidence=confidence,
    )


def schedule_topic_reply_html(result: Optional[ScheduleApplyResult]) -> str:
    if result and result.applied:
        safe_summary = html.escape(result.summary or "")
        return sch_txt.SCHEDULE_TOPIC_APPLIED.format(summary=safe_summary)
    if result and result.summary:
        return html.escape(result.summary)
    return sch_txt.SCHEDULE_TOPIC_NOT_UNDERSTOOD


def schedule_admin_dm_addon(result: ScheduleApplyResult) -> str:
    if not result.applied:
        return ""
    return (
        "=== ОБНОВЛЕНИЕ РАСПИСАНИЯ (только что применено из сообщения админа) ===\n"
        f"{result.summary}\n"
        "Кратко подтверди админу, что записал в расписание. Не выдумывай других изменений."
    )
