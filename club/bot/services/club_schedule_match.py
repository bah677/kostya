"""Сверка событий расписания: перенос обновляет строку, а не плодит дубль."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

MSK = ZoneInfo("Europe/Moscow")

# Перенос в пределах дня (19:00 → 21:00, 6:30 → 8:00).
_SIMILAR_GAP = timedelta(hours=5)
# Два разбора одной и той же строчки.
_NEAR_DUPLICATE_GAP = timedelta(minutes=45)
# Единственное событие этого типа за день — считаем переносом.
_SOLE_MOVE_GAP = timedelta(hours=8)
_NEAR_UPDATE_GAP = timedelta(hours=3)

_TOKEN_RE = re.compile(r"[a-zа-я0-9]+", re.IGNORECASE)
_STOP = {
    "и",
    "в",
    "на",
    "по",
    "с",
    "к",
    "о",
    "об",
    "от",
    "для",
    "это",
    "клуб",
    "the",
}


def aware_msk(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=MSK)
    return dt.astimezone(MSK)


def _norm_title(title: str) -> str:
    return " ".join(_TOKEN_RE.findall((title or "").lower().replace("ё", "е")))


def titles_similar(a: str, b: str) -> bool:
    na, nb = _norm_title(a), _norm_title(b)
    if not na or not nb:
        return False
    if na == nb or na in nb or nb in na:
        return True
    ta = {t for t in na.split() if t not in _STOP}
    tb = {t for t in nb.split() if t not in _STOP}
    if not ta or not tb:
        return False
    inter = len(ta & tb)
    return inter / min(len(ta), len(tb)) >= 0.6


def _gap(a: datetime, b: datetime) -> timedelta:
    return abs(aware_msk(a) - aware_msk(b))


def same_slot(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Одно и то же событие, записанное дважды (в том числе после переноса)."""
    gap = _gap(a["starts_at"], b["starts_at"])
    if a.get("series_id") != b.get("series_id") or a.get("series_day") != b.get("series_day"):
        return False
    return _norm_title(a.get("title", "")) == _norm_title(b.get("title", "")) and gap == timedelta(
        0
    )


def pick_supersede_target(
    existing: Sequence[Dict[str, Any]],
    *,
    starts_at: datetime,
    title: str,
    content_type: str,
) -> Optional[Dict[str, Any]]:
    """Какую активную строку обновить вместо вставки новой."""
    day = aware_msk(starts_at).date()
    ctype = (content_type or "other").strip()
    day_rows: List[Dict[str, Any]] = []
    for ev in existing:
        if ev.get("is_cancelled"):
            continue
        if (ev.get("recurrence") or "none") != "none":
            continue
        st = ev.get("starts_at")
        if not isinstance(st, datetime):
            continue
        if aware_msk(st).date() != day:
            continue
        day_rows.append(ev)
    typed = [ev for ev in day_rows if (ev.get("content_type") or "other") == ctype]
    pool = typed or [
        ev
        for ev in day_rows
        if titles_similar(str(ev.get("title") or ""), title)
    ]
    if not pool:
        return None

    def _rank(ev: Dict[str, Any]) -> Tuple[int, float]:
        st = ev["starts_at"]
        gap = _gap(st, starts_at).total_seconds()
        similar = 0 if titles_similar(str(ev.get("title") or ""), title) else 1
        return (similar, gap)

    best = min(pool, key=_rank)
    gap = _gap(best["starts_at"], starts_at)
    similar = titles_similar(str(best.get("title") or ""), title)
    if similar and gap <= _SIMILAR_GAP:
        return best
    if gap <= _NEAR_UPDATE_GAP:
        return best
    same_type = [ev for ev in pool if (ev.get("content_type") or "other") == ctype]
    if len(same_type) == 1 and gap <= _SOLE_MOVE_GAP:
        return best
    return None


def _freshness(ev: Dict[str, Any]) -> Tuple[datetime, int]:
    stamp = ev.get("updated_at") or ev.get("created_at") or ev.get("starts_at")
    if not isinstance(stamp, datetime):
        stamp = datetime.min.replace(tzinfo=MSK)
    return (aware_msk(stamp), int(ev.get("id") or 0))


def duplicate_cancel_plan(
    events: Sequence[Dict[str, Any]],
) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
    """Пары (кого снять, кого оставить) среди активных разовых событий."""
    groups: Dict[Tuple[Any, str], List[Dict[str, Any]]] = {}
    for ev in events:
        if ev.get("is_cancelled"):
            continue
        if (ev.get("recurrence") or "none") != "none":
            continue
        st = ev.get("starts_at")
        if not isinstance(st, datetime):
            continue
        key = (aware_msk(st).date(), (ev.get("content_type") or "other"))
        groups.setdefault(key, []).append(ev)

    plan: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    for rows in groups.values():
        if len(rows) < 2:
            continue
        parent = list(range(len(rows)))

        def find(i: int) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def union(i: int, j: int) -> None:
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[rj] = ri

        for i in range(len(rows)):
            for j in range(i + 1, len(rows)):
                if same_slot(rows[i], rows[j]):
                    union(i, j)
        clusters: Dict[int, List[Dict[str, Any]]] = {}
        for i, ev in enumerate(rows):
            clusters.setdefault(find(i), []).append(ev)
        for cluster in clusters.values():
            if len(cluster) < 2:
                continue
            keeper = max(cluster, key=_freshness)
            for ev in cluster:
                if int(ev.get("id") or 0) != int(keeper.get("id") or 0):
                    plan.append((ev, keeper))
    return plan
