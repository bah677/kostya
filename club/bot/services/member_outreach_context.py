"""Dated DM evidence and local repeat checks shared by member mailings."""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from zoneinfo import ZoneInfo

from bot.services.member_profile_service import build_member_profile_prompt_addon

MSK = ZoneInfo("Europe/Moscow")


def aware_msk(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=MSK) if value.tzinfo is None else value.astimezone(MSK)


def format_dated_history(messages, *, now=None, users_only=False):
    now = now or datetime.now(MSK)
    lines = []
    for message in messages:
        is_user = message.get("role") == "user"
        if users_only and not is_user:
            continue
        at = aware_msk(message.get("created_at"))
        # Undated/old bot output must never become a fresh personal request.
        if at is None or at < now - timedelta(days=30):
            continue
        text = str(message.get("content") or "").strip()
        if not text or (is_user and text.startswith(("/", "[нажата кнопка:"))):
            continue
        label = "Участник" if is_user else "Бот (только для проверки повторов)"
        lines.append(f"{at:%d.%m.%Y %H:%M} МСК — {label}: {text[:900]}")
    return "\n".join(lines[-12:]) or "(свежих реплик нет)"


def outreach_profile_addon(profile, *, now=None):
    """Historical goals remain available to replies, but do not drive unsolicited DMs."""
    now = now or datetime.now(MSK)
    profile = dict(profile or {})
    last_dm = aware_msk(profile.get("last_dm_at"))
    if last_dm is None or last_dm < now - timedelta(days=30):
        profile.pop("stated_goals", None)
        profile.pop("topics_json", None)
    return build_member_profile_prompt_addon(profile)


def plain_normalized(text):
    text = html.unescape(re.sub(r"<[^>]*>", " ", text or ""))
    return " ".join(re.findall(r"[а-яa-z0-9]+", text.lower().replace("ё", "е")))


def repeats_recent_message(draft, history):
    """Catch rephrased copies, as well as a repeated quote in different wrappers."""
    from bot.services.club_scripture_pulse import extract_scripture_refs, normalize_scripture_ref

    candidate = plain_normalized(draft)
    refs = {normalize_scripture_ref(r) for r in extract_scripture_refs(draft)}
    for message in history:
        if message.get("role") != "assistant":
            continue
        old = message.get("content") or ""
        if refs & {normalize_scripture_ref(r) for r in extract_scripture_refs(old)}:
            return True
        previous = plain_normalized(old)
        if min(len(candidate), len(previous)) >= 80:
            if SequenceMatcher(None, candidate, previous, autojunk=False).ratio() >= 0.82:
                return True
    return False
