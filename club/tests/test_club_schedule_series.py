"""Calendar edits and send retries, using session-private PostgreSQL tables."""

import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

import asyncpg
import pytest

from bot.services.club_schedule_extractor import MSK
from bot.services.club_schedule_service import try_apply_schedule_from_admin_topic
from storage.db.club_schedule import ClubScheduleMixin


class Storage(ClubScheduleMixin):
    def __init__(self, conn):
        self.conn = conn

    @asynccontextmanager
    async def get_connection(self):
        yield self.conn

    async def log_interaction(self, **kwargs):
        pass


@pytest.mark.skipif(not os.getenv("CLUB_TEST_DATABASE_URL"), reason="requires PostgreSQL")
def test_admin_calendar_and_notice_lifecycle():
    asyncio.run(_calendar_and_notices())


async def _calendar_and_notices():
    conn = await asyncpg.connect(os.environ["CLUB_TEST_DATABASE_URL"])
    try:
        async with conn.transaction():
            await conn.execute("SET LOCAL search_path TO pg_temp")
            await conn.execute("CREATE TEMP TABLE users(user_id bigint primary key)")
            migrations = Path(__file__).resolve().parents[1] / "migrations"
            for number in ("021", "034", "043", "044"):
                await conn.execute(next(migrations.glob(number + "_*.sql")).read_text())
            await conn.execute("INSERT INTO users VALUES (1),(2)")
            store = Storage(conn)
            now = datetime.now(MSK)
            first = (now + timedelta(days=1)).replace(hour=19, minute=0, second=0, microsecond=0)
            old = first + timedelta(days=1)
            tid = await store.insert_club_schedule_event(
                starts_at=old,
                title="Проверка календаря",
                recurrence="weekly",
                recurrence_dow=old.weekday(),
            )
            await store.expand_series(through=old.date() + timedelta(days=8))
            event = await conn.fetchval(
                "SELECT id FROM club_schedule_events WHERE series_id=$1 ORDER BY starts_at LIMIT 1",
                tid,
            )
            assert await store.try_claim_air_send(
                event_id=event, user_id=1, kind="invite", announced_starts_at=old
            )
            assert await store.try_claim_air_send(
                event_id=event, user_id=2, kind="reminder", announced_starts_at=old
            )
            days = (
                "понедельникам",
                "вторникам",
                "средам",
                "четвергам",
                "пятницам",
                "субботам",
                "воскресеньям",
            )
            body = f"Теперь «Проверка календаря» по {days[first.weekday()]} в 19:00."
            for repeat in range(2):
                result = await try_apply_schedule_from_admin_topic(
                    store, None, author_id=1, text=body, chat_id=-1, message_id=7
                )
                assert result.applied and result.event_ids == [tid]
                assert (
                    await conn.fetchval(
                        "SELECT starts_at FROM club_schedule_events WHERE id=$1", event
                    )
                    == first
                )
            assert (
                await conn.fetchval(
                    "SELECT count(*) FROM club_schedule_events WHERE series_id=$1 AND starts_at=$2",
                    tid,
                    first,
                )
                == 1
            )
            due = await store.list_air_invites_out_of_date(now=now)
            assert {r["user_id"] for r in due} == {1, 2}
            for r in due:
                claim = dict(
                    event_id=event,
                    user_id=r["user_id"],
                    kind="correction",
                    announced_starts_at=first,
                    corrects_send_id=r["corrects_send_id"],
                    pending=True,
                )
                assert await store.try_claim_air_send(**claim)
                assert not await store.try_claim_air_send(**claim)
                await store.finish_air_send(
                    event,
                    r["user_id"],
                    "correction",
                    status="retry",
                    corrects_send_id=r["corrects_send_id"],
                )
                assert await store.try_claim_air_send(**claim)
                await store.finish_air_send(
                    event,
                    r["user_id"],
                    "correction",
                    status="sent",
                    corrects_send_id=r["corrects_send_id"],
                )
            assert not await store.list_air_invites_out_of_date(now=now)
            await conn.execute(
                "UPDATE club_schedule_events SET starts_at=$2 WHERE id=$1", event, old
            )
            assert len(await store.list_air_invites_out_of_date(now=now)) == 2
            await conn.execute(
                "UPDATE club_schedule_events SET is_cancelled=true WHERE id=$1", event
            )
            assert all(r["is_cancelled"] for r in await store.list_air_invites_out_of_date(now=now))
    finally:
        await conn.close()


def test_local_two_weekend_series_without_provider():
    from bot.services.club_schedule_local import parse_local_edits

    now = datetime(2026, 12, 4, 10, tzinfo=MSK)
    rows = [
        dict(title=name, recurrence="weekly", content_type="other", starts_at=now)
        for name in ("Серия А", "Серия Б")
    ]
    result = parse_local_edits(
        "Теперь «Серия А» по субботам в 19:00, а «Серия Б» по воскресеньям в 20:00.",
        rows,
        [],
        now=now,
    )
    assert [(e.title, e.starts_at.day, e.starts_at.hour, e.recurrence) for e in result] == [
        ("Серия А", 5, 19, "weekly"),
        ("Серия Б", 6, 20, "weekly"),
    ]
    assert (
        parse_local_edits(
            "Теперь «Серия А» по субботам в 19:00, а «Другая» в 18:00.", rows, [], now=now
        )
        is None
    )
    assert (
        parse_local_edits("А если «Серия А» теперь по субботам в 19:00?", rows, [], now=now) is None
    )


def test_local_add_and_reply_to_single_occurrence():
    from bot.services.club_schedule_local import parse_local_edits

    now = datetime(2026, 12, 4, 10, tzinfo=MSK)
    result = parse_local_edits("Добавь эфир «Пример» по субботам в 19:00", [], [], now=now)
    assert result[0].action == "upsert" and result[0].recurrence == "weekly"
    rows = [
        dict(
            title="Пример", recurrence="none", content_type="air", starts_at=now + timedelta(days=1)
        )
    ]
    result = parse_local_edits(
        "Перенеси только на этой неделе на воскресенье в 18:00",
        [],
        rows,
        reply_text="Пример",
        now=now,
    )
    assert result[0].starts_at.day == 6 and result[0].previous_starts_at == rows[0]["starts_at"]


def test_new_and_edited_messages_reach_admin_topic_handler(monkeypatch):
    from unittest.mock import AsyncMock
    from aiogram import Bot, Dispatcher
    from aiogram.types import Update
    from bot.features.club_schedule import ClubScheduleFeature
    from config import Config

    monkeypatch.setattr(Config, "resolved_admin_group_id", lambda self: -123456)

    async def route():
        bot = Bot("123456:offline-test-only")
        dp = Dispatcher()
        feature = ClubScheduleFeature(None, bot)
        feature._handle_topic_correction = AsyncMock()
        feature.register_handlers(dp)
        from config import config

        try:
            for i, kind in enumerate(("message", "edited_message"), 1):
                payload = {
                    "message_id": 88,
                    "date": 1796367600,
                    "message_thread_id": config.CLUB_SCHEDULE_ADMIN_TOPIC_ID,
                    "chat": {"id": -123456, "type": "supergroup", "title": "test"},
                    "from": {"id": 789, "is_bot": False, "first_name": "Test"},
                    "text": "Теперь «Тест» по субботам в 19:00",
                }
                update = Update.model_validate(
                    {"update_id": i, kind: payload}, context={"bot": bot}
                )
                await dp.feed_update(bot, update)
            assert feature._handle_topic_correction.await_count == 2
        finally:
            await bot.session.close()

    asyncio.run(route())
