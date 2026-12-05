"""Подписчики русскоязычных молитвенных каналов для админской сводки."""

import asyncio
import json
import logging
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from youtube_prayer.channel_stats import load_snapshot, snapshots_dir
from youtube_shorts.tg_channel_publish import tg_channel_id_for

logger = logging.getLogger(__name__)


def _instagram_followers():
    from scripts.instagram_prayers.connect import ACCOUNT, CONFIG, FACEBOOK_GRAPH, GRAPH, USERNAME, lookup

    credentials = json.loads(CONFIG.read_text())
    facebook = credentials.get("login") == "facebook"
    node = "/" + ACCOUNT if facebook else "/me"
    result = lookup(node + "?fields=username,followers_count", credentials["access_token"],
                    "Статистика", graph=FACEBOOK_GRAPH if facebook else GRAPH)
    if result["username"].casefold() != USERNAME:
        raise ValueError("Другой аккаунт Instagram")
    return int(result["followers_count"])


def _daily_counts(folder, today, counts):
    """Сохраняем только измеренные значения. Пропущенный день не заменяется нулём."""
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "prayer_subscribers.sqlite3")
    try:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS subscribers (
                day TEXT, channel TEXT, subscribers INTEGER NOT NULL,
                PRIMARY KEY(day, channel))""")
            db.executemany("INSERT INTO subscribers VALUES (?, ?, ?) "
                           "ON CONFLICT(day, channel) DO UPDATE SET subscribers=excluded.subscribers",
                           [(today.isoformat(), name, n) for name, n in counts.items() if isinstance(n, int)])
            yesterday = (today - timedelta(days=1)).isoformat()
            return dict(db.execute("SELECT channel, subscribers FROM subscribers WHERE day=?", (yesterday,)))
    finally:
        db.close()


def _youtube_count(folder, day):
    snapshot = load_snapshot(folder, day.isoformat())
    return ((snapshot or {}).get("channel") or {}).get("subscribers")


async def prayer_social_stats(bot):
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    yesterday = today - timedelta(days=1)
    folder = snapshots_dir()
    yt_day = today
    youtube = _youtube_count(folder, today)
    if youtube is None:
        yt_day = yesterday
        youtube = _youtube_count(folder, yesterday)
    tg, ig = await asyncio.gather(
        bot.get_chat_member_count(tg_channel_id_for("ru"), request_timeout=12),
        asyncio.to_thread(_instagram_followers),
        return_exceptions=True,
    )
    counts = {"Telegram": tg, "Instagram": ig}
    try:
        previous = _daily_counts(folder, today, counts)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("История подписчиков недоступна (%s)", type(exc).__name__)
        previous = {}
    previous["YouTube"] = _youtube_count(folder, yt_day - timedelta(days=1))
    lines = ["<b>Подписчики</b>"]
    for name, count in (("YouTube", youtube), *counts.items()):
        if not isinstance(count, int):
            logger.warning("Подписчики %s недоступны", name)
            lines.append(f"{name} · н/д")
            continue
        before = previous.get(name)
        if before is None:
            change = "нет вчерашнего замера"
        else:
            delta = count - before
            change = f"{delta:+d}" if delta else "0"
        value = f"{count:,}".replace(",", " ")
        lines.append(f"{name} {value} ({change})")
    return "\n".join(lines)
