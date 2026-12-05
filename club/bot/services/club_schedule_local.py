"""Recognize explicit Russian schedule edits against the local club calendar."""

import re
from datetime import datetime, timedelta

from bot.services.club_schedule_extractor import ExtractedScheduleEvent, MSK
from bot.services.club_schedule_match import aware_msk

_DAYS = (
    r"понедельник\w*",
    r"вторник\w*",
    r"сред(?:а|у|ы|ам|е)",
    r"четверг\w*",
    r"пятниц\w*",
    r"суббот\w*",
    r"воскресень\w*",
)
_DAY = re.compile(r"\b(?:" + "|".join(_DAYS) + r")\b")
_CLOCK = re.compile(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b")
_MOVE = re.compile(r"перен[её]с|перенос|перенест|переех|перемест|сдви|теперь|отнын|впредь")
_CANCEL = re.compile(r"отмен[ияиуе]|отмени|сним[иа]|снят")
_WEEKLY = re.compile(
    r"еженедел|кажд\w*\s+(?:недел|"
    + "|".join(_DAYS)
    + r")|\bпо\s+(?:"
    + "|".join(_DAYS)
    + r")|теперь|отныне|впредь|запомни|больше не"
)
_ONCE = re.compile(
    r"разово|одноразов|только (?:на |в )?(?:эт|ближайш)|на этот раз|завтра|сегодня|на этой неделе"
)
_DATE = re.compile(r"(?<![\d.])([0-3]?\d)[./]([01]?\d)(?:[./](\d{4}))?(?![\d.])")


_QUOTED = re.compile(r"[«\"]([^«»\"]{2,200})[»\"]")
_ALL = re.compile(r"всю серию|все будущие|все дальнейшие|совсем|навсегда")
_ADD = re.compile(r"^\s*(?:добавь|добавить|поставь|создай|запиши)\b")


def _weekday(word):
    return next(i for i, pattern in enumerate(_DAYS) if re.fullmatch(pattern, word))


def parse_local_edits(text, templates, occurrences, *, reply_text="", now=None):
    """Return None for unsupported language. Never apply a partially parsed list."""
    now = aware_msk(now or datetime.now(MSK))
    body = text.casefold().replace("ё", "е")
    # A dictated correction can include a question to the admin before the actual instructions.
    if "?" in body and re.search(r"внести изменени|изменить расписание", body):
        clear_part = re.search(
            r"(?:переехал|переносится|теперь).+?(?:запомни|еженедел)", body, re.S
        )
        if clear_part:
            body = body[: clear_part.end()]
            body = body[body.rfind("?", 0, clear_part.start()) + 1 :]
    adding = bool(_ADD.search(body))
    if (
        "?" in body
        or re.search(r"\b(?:если|может быть|не (?:перен\w*|отмен\w*|сдви\w*)|оставь как)\b", body)
        or not (adding or _MOVE.search(body) or _CANCEL.search(body) or _WEEKLY.search(body))
    ):
        return None
    titles = sorted({r["title"] for r in templates + occurrences}, key=len, reverse=True)
    names = {t.casefold().replace("ё", "е"): t for t in titles}
    quoted_titles = _QUOTED.findall(text)
    if adding:
        if len(quoted_titles) != 1:
            return None
        new_title = quoted_titles[0].strip()
        names.setdefault(new_title.casefold().replace("ё", "е"), new_title)
    if not names or any(t.casefold().replace("ё", "е") not in names for t in quoted_titles):
        return None
    pattern = re.compile("|".join(re.escape(t) for t in names))
    matches = list(pattern.finditer(body))
    if not matches:
        quoted = {names[m[0]] for m in pattern.finditer(reply_text.casefold().replace("ё", "е"))}
        if len(quoted) != 1:
            return None
        parts = [(quoted.pop(), body)]
    else:
        parts = []
        prefix = body[: matches[0].start()]
        for n, m in enumerate(matches):
            end = matches[n + 1].start() if n + 1 < len(matches) else len(body)
            parts.append((names[m[0]], body[m.end() : end]))
        if len(parts) == 1:
            parts[0] = (parts[0][0], prefix + " " + parts[0][1])
    once, weekly = bool(_ONCE.search(body)), bool(_WEEKLY.search(body))
    events = []
    if once and weekly and len(parts) > 1:
        return None
    for index, (title, part) in enumerate(parts):
        if (
            not _CLOCK.search(part)
            and not _CANCEL.search(part)
            and any(other == title for other, _ in parts[index + 1 :])
        ):
            continue
        cancel = bool(_CANCEL.search(part)) or (len(parts) == 1 and bool(_CANCEL.search(body)))
        # Dotted day.month followed by a clock is a date ("05.12 в 19:00").
        calendar_part = re.sub(r"\b(\d{1,2})\.(\d{1,2})(?=\s+(?:в\s+)?\d{1,2}[:.])", r"\1/\2", part)
        clocks = list(_CLOCK.finditer(calendar_part))
        days = list(_DAY.finditer(part))
        # Never silently ignore a second instruction, old time or calendar date.
        if len(clocks) > 1 or len(days) > 2 or (len(days) == 2 and not re.search(r"\bс\s+", part)):
            return None
        no_clock = _CLOCK.sub("", calendar_part)
        dates = list(_DATE.finditer(no_clock))
        if len(dates) > 1 or (not clocks and not cancel):
            return None
        dow = _weekday(days[-1][0]) if days else None
        prev_dow = _weekday(days[0][0]) if len(days) == 2 else None
        if dates:
            d = dates[0]
            try:
                day = now.date().replace(year=int(d[3] or now.year), month=int(d[2]), day=int(d[1]))
            except ValueError:
                return None
        elif "послезавтра" in part:
            day = now.date() + timedelta(days=2)
        elif "завтра" in part:
            day = now.date() + timedelta(days=1)
        elif "сегодня" in part:
            day = now.date()
        elif cancel and _ALL.search(part):
            day = now.date()
        elif dow is not None:
            day = now.date() + timedelta(days=(dow - now.weekday()) % 7)
        else:
            return None
        if dow is not None and day.weekday() != dow:
            return None
        series = [r for r in templates if r["title"] == title]
        recurring = bool(
            series and (weekly or (cancel and _ALL.search(part))) and not once and not dates
        )
        if series and not recurring and not (once or dates):
            return None
        if recurring and len({r["recurrence"] for r in series}) != 1:
            return None
        candidates = series if recurring else [r for r in occurrences if r["title"] == title]
        if prev_dow is not None:
            candidates = [r for r in candidates if aware_msk(r["starts_at"]).weekday() == prev_dow]
        if cancel and not recurring:
            candidates = [r for r in candidates if aware_msk(r["starts_at"]).date() == day]
        if adding and not candidates:
            candidates = [dict(starts_at=now, content_type="air" if "эфир" in body else "other")]
        if not candidates or (cancel and not clocks and len(candidates) != 1):
            return None
        old = aware_msk(candidates[0]["starts_at"])
        hour, minute = map(int, clocks[0].groups()) if clocks else (old.hour, old.minute)
        start = datetime.combine(day, now.time(), tzinfo=MSK).replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        if start < now and dow is not None and not dates and not once:
            start += timedelta(days=7)
        if cancel and recurring and _ALL.search(part):
            start = now
        elif start < now:
            return None
        rec = (
            ("weekly" if weekly and not once else "none")
            if adding
            else (candidates[0]["recurrence"] if recurring else "none")
        )
        previous_start = None
        if not adding and not recurring and not cancel:
            # Select the single occurrence in the requested week (or the sole one-off).
            week = day - timedelta(days=day.weekday())
            same_week = [
                r
                for r in candidates
                if week <= aware_msk(r["starts_at"]).date() < week + timedelta(days=7)
            ]
            if len(same_week) == 1:
                previous_start = same_week[0]["starts_at"]
            elif len(candidates) == 1:
                previous_start = candidates[0]["starts_at"]
            else:
                return None
        events.append(
            ExtractedScheduleEvent(
                action="upsert" if adding else "cancel" if cancel else "move",
                starts_at=start,
                ends_at=None,
                title=title,
                content_type=candidates[0]["content_type"],
                is_cancelled=cancel,
                recurrence=rec,
                recurrence_dow=start.weekday() if rec == "weekly" else None,
                previous_dow=prev_dow,
                previous_starts_at=previous_start,
            )
        )
    return events
