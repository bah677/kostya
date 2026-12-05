"""Перенос расписания обновляет строку, а напоминание не держится за старый час."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

from bot.services.club_air_invite import (
    format_air_cancelled_html,
    format_air_moved_html,
    run_schedule_revision_notices,
)
from bot.services.club_schedule_extractor import ExtractedScheduleEvent
from bot.services.club_schedule_match import (
    duplicate_cancel_plan,
    pick_supersede_target,
    titles_similar,
)
from bot.services.club_schedule_service import (
    apply_extracted_events,
    build_schedule_prompt_addon,
)
from openai_client.member_agent_verifier import schedule_clock_conflict

MSK = ZoneInfo("Europe/Moscow")


def _ev(**kwargs):
    base = {
        "id": 1,
        "starts_at": datetime(2026, 11, 1, 19, 0, tzinfo=MSK),
        "title": "Эфир о прощении",
        "content_type": "air",
        "recurrence": "none",
        "is_cancelled": False,
        "updated_at": datetime(2026, 10, 30, 12, 0, tzinfo=MSK),
        "created_at": datetime(2026, 10, 30, 12, 0, tzinfo=MSK),
    }
    base.update(kwargs)
    return base


def test_titles_similar_move_same_meaning():
    assert titles_similar("Эфир о прощении", "прощении")
    assert not titles_similar("Утренняя молитва", "Вечерняя молитва")


def test_pick_updates_sole_air_when_time_moves():
    old = _ev()
    found = pick_supersede_target(
        [old],
        starts_at=datetime(2026, 11, 1, 21, 0, tzinfo=MSK),
        title="Вопросы и ответы",
        content_type="air",
    )
    assert found is old


def test_pick_does_not_merge_morning_and_evening_prayer():
    morning = _ev(
        id=1,
        starts_at=datetime(2026, 11, 1, 6, 30, tzinfo=MSK),
        title="Утренняя молитва",
        content_type="prayer",
    )
    found = pick_supersede_target(
        [morning],
        starts_at=datetime(2026, 11, 1, 21, 0, tzinfo=MSK),
        title="Вечерняя молитва",
        content_type="prayer",
    )
    assert found is None


def test_duplicate_plan_keeps_newer_copy_of_same_air():
    old = _ev(id=1, updated_at=datetime(2026, 10, 30, 12, 0, tzinfo=MSK))
    new = _ev(
        id=2,
        starts_at=old["starts_at"],
        updated_at=datetime(2026, 10, 31, 18, 0, tzinfo=MSK),
    )
    plan = duplicate_cancel_plan([old, new])
    assert len(plan) == 1
    loser, keeper = plan[0]
    assert loser["id"] == 1
    assert keeper["id"] == 2


def test_duplicate_plan_keeps_two_prayers():
    morning = _ev(
        id=1,
        starts_at=datetime(2026, 11, 1, 6, 30, tzinfo=MSK),
        title="Утренняя молитва",
        content_type="prayer",
    )
    evening = _ev(
        id=2,
        starts_at=datetime(2026, 11, 1, 21, 0, tzinfo=MSK),
        title="Вечерняя молитва",
        content_type="prayer",
    )
    assert duplicate_cancel_plan([morning, evening]) == []


class _MemSchedule:
    @asynccontextmanager
    async def schedule_transaction(self):
        yield self

    def __init__(self, events):
        self.events = events
        self.next_id = max((e["id"] for e in events), default=0) + 1
        self.logs = []

    async def list_club_schedule_events(self, *, from_at, to_at, limit=50, **kwargs):
        content_types = kwargs.get("content_types")
        out = []
        for ev in self.events:
            if ev.get("is_cancelled"):
                continue
            if (ev.get("recurrence") or "none") != "none":
                continue
            st = ev["starts_at"]
            if st < from_at or st >= to_at:
                continue
            if content_types and ev.get("content_type") not in content_types:
                continue
            out.append(ev)
        return out[:limit]

    async def update_club_schedule_event(self, event_id, **kwargs):
        for ev in self.events:
            if ev["id"] == event_id and not ev.get("is_cancelled"):
                ev["starts_at"] = kwargs["starts_at"]
                ev["title"] = kwargs["title"]
                ev["content_type"] = kwargs["content_type"]
                ev["updated_at"] = datetime(2026, 10, 31, 19, 0, tzinfo=MSK)
                return dict(ev)
        return None

    async def insert_club_schedule_event(self, **kwargs):
        eid = self.next_id
        self.next_id += 1
        self.events.append(
            {
                "id": eid,
                "is_cancelled": False,
                "recurrence": kwargs.get("recurrence") or "none",
                "starts_at": kwargs["starts_at"],
                "title": kwargs["title"],
                "content_type": kwargs["content_type"],
                "updated_at": datetime(2026, 10, 31, 19, 0, tzinfo=MSK),
                "created_at": datetime(2026, 10, 31, 19, 0, tzinfo=MSK),
            }
        )
        return eid

    async def cancel_club_schedule_near(self, **kwargs):
        return 0

    async def log_interaction(self, **kwargs):
        self.logs.append(kwargs)


def test_apply_reschedule_updates_same_row():
    asyncio.run(_apply_reschedule_updates_same_row())


async def _apply_reschedule_updates_same_row():
    store = _MemSchedule([_ev()])
    result = await apply_extracted_events(
        store,
        [
            ExtractedScheduleEvent(
                action="upsert",
                starts_at=datetime(2026, 11, 1, 21, 0, tzinfo=MSK),
                ends_at=None,
                title="Эфир о прощении",
                content_type="air",
                is_cancelled=False,
            )
        ],
        source="admin_topic", source_admin_id=42,
    )
    assert result.event_ids == [1]
    assert store.events[0]["starts_at"].hour == 21
    assert any(log["event_type"] == "schedule_event_updated" for log in store.logs)
    assert "обновлено" in result.summary


def test_prompt_says_schedule_overrides_history():
    text = build_schedule_prompt_addon(
        [_ev(starts_at=datetime(2026, 11, 1, 21, 0, tzinfo=MSK))]
    )
    assert "21:00" in text
    assert "КОНЕЦ РАСПИСАНИЯ" in text
    assert "расписание обновили" in text


def test_clock_conflict_blocks_stale_hour_from_outside_schedule():
    schedule = (
        "=== РАСПИСАНИЕ КЛУБА ===\n"
        "- 01.11 21:00 — эфир: Прощение\n"
        "=== КОНЕЦ РАСПИСАНИЯ ===\n"
        "В истории бот писал: эфир в 19:00"
    )
    blocked = schedule_clock_conflict(
        "Напоминаю: эфир сегодня в 19:00", schedule
    )
    assert blocked is not None
    assert blocked.ok is False
    ok = schedule_clock_conflict(
        "Эфир сегодня в 21:00, загляни если получится", schedule
    )
    assert ok is None


def test_moved_notice_names_old_and_new_time():
    html = format_air_moved_html(
        {
            "title": "Эфир",
            "told_starts_at": datetime(2026, 11, 1, 19, 0, tzinfo=MSK),
            "starts_at": datetime(2026, 11, 1, 21, 0, tzinfo=MSK),
        },
        datetime(2026, 11, 1, 21, 0, tzinfo=MSK),
    )
    assert "19:00" in html
    assert "21:00" in html
    assert "обновили" in html


def test_cancel_notice_does_not_invent_a_new_time():
    html = format_air_cancelled_html(
        {
            "title": "Эфир",
            "told_starts_at": datetime(2026, 11, 1, 19, 0, tzinfo=MSK),
        }
    )
    assert "19:00" in html
    assert "не состоится" in html


class _RevStore:
    def __init__(self, rows, successors=None):
        self.rows = rows
        self.successors = successors or []
        self.claims = []
        self.logs = []

    async def list_air_invites_out_of_date(self, *, now):
        return self.rows

    async def list_club_schedule_events(self, **kwargs):
        return self.successors

    async def try_claim_air_send(self, **kwargs):
        self.claims.append(kwargs)
        return True

    async def finish_air_send(self, *args, **kwargs):
        self.finished = kwargs

    async def log_interaction(self, **kwargs):
        self.logs.append(kwargs)


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, uid, text, **kwargs):
        self.sent.append((uid, text))


def test_revision_tells_invitees_the_new_time():
    asyncio.run(_revision_tells_invitees_the_new_time())


async def _revision_tells_invitees_the_new_time():
    store = _RevStore(
        [
            {
                "event_id": 7,
                "user_id": 42,
                "title": "Эфир о прощении",
                "content_type": "air",
                "is_cancelled": False,
                "starts_at": datetime(2026, 11, 1, 21, 0, tzinfo=MSK),
                "told_starts_at": datetime(2026, 11, 1, 19, 0, tzinfo=MSK),
            }
        ]
    )
    bot = _Bot()
    stats = await run_schedule_revision_notices(store, bot)
    assert stats["sent"] == 1
    assert "21:00" in bot.sent[0][1]
    assert "19:00" in bot.sent[0][1]
    assert store.claims[0]["kind"] == "correction"


def test_revision_stays_quiet_when_duplicate_has_the_same_clock():
    asyncio.run(_revision_stays_quiet_when_duplicate_has_the_same_clock())


async def _revision_stays_quiet_when_duplicate_has_the_same_clock():
    store = _RevStore(
        [
            {
                "event_id": 7,
                "user_id": 42,
                "title": "Эфир",
                "content_type": "air",
                "is_cancelled": True,
                "starts_at": datetime(2026, 11, 1, 19, 0, tzinfo=MSK),
                "told_starts_at": datetime(2026, 11, 1, 19, 0, tzinfo=MSK),
            }
        ],
        successors=[
            _ev(
                id=8, title="Эфир",
                starts_at=datetime(2026, 11, 1, 19, 0, tzinfo=MSK),
            )
        ],
    )
    bot = _Bot()
    stats = await run_schedule_revision_notices(store, bot)
    assert stats["sent"] == 0
    assert bot.sent == []
    assert store.claims[0]["kind"] == "cancel_notice"
