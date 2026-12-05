"""Короткая ночная сводка клуба и данные для исторических графиков."""

from datetime import datetime, time, timedelta
from html import escape
from zoneinfo import ZoneInfo

from bot.services.club_report_collect import ClubReportDailyCollector
from bot.services.revenue_chart import format_club_revenue
from bot.services.report_exclude import sql_exclude_users


async def collect_club_stats(pool):
    msk = ZoneInfo("Europe/Moscow")
    end = datetime.combine(datetime.now(msk).date(), time.min, tzinfo=msk)
    start = end - timedelta(days=1)
    exclude, ids = sql_exclude_users("m.user_id", start_param=4)
    activity = await pool.fetchrow(
        f"""
        WITH active AS (
            SELECT m.user_id, u.created_at AS registered,
                   MAX(m.created_at) >= $1 AS today,
                   COUNT(DISTINCT (m.created_at AT TIME ZONE 'Europe/Moscow')::date) AS days
            FROM messages m LEFT JOIN users u ON u.user_id = m.user_id
            WHERE m.created_at >= $2 AND m.created_at < $3
              AND m.chat_id > 0 AND m.role = 'user' {exclude}
            GROUP BY m.user_id, u.created_at
        )
        SELECT COUNT(*) FILTER (WHERE today) AS dau, COUNT(*) AS mau,
               COUNT(*) FILTER (WHERE today AND registered < $1::timestamptz) AS dau_old,
               COUNT(*) FILTER (WHERE registered < $2::timestamptz OR days > 1) AS mau_old
        FROM active
        """,
        start, end - timedelta(days=30), end, *ids,
    )
    exclude, ids = sql_exclude_users("at.user_id", start_param=3)
    sources = await pool.fetch(
        f"""
        WITH first_touch AS (
            SELECT DISTINCT ON (at.user_id) at.user_id, at.created_at,
                   NULLIF(TRIM(rk.name), '') AS source_name,
                   LOWER(COALESCE(NULLIF(TRIM(at.channel_type), ''), TRIM(rk.type), '')) AS channel
            FROM attribution_touches at
            LEFT JOIN ref_keys rk ON rk.ref_key = at.ref_key
            WHERE at.source_type = 'start' AND at.created_at >= $1 AND at.created_at < $2
              {exclude}
            ORDER BY at.user_id, at.created_at, at.id
        ), cohort AS (
            SELECT CASE
                     WHEN channel IN ('biblia_bot', 'библия бот', 'библия-бот') THEN 'БиблияБот'
                     WHEN channel IN ('костя соцсети', 'tg') THEN
                         'Соцсети · ' || COALESCE(source_name, 'аккаунт не указан')
                     WHEN channel = 'костя рефералка' THEN 'Реферальные ссылки'
                     ELSE 'Другие источники'
                   END AS source,
                   EXISTS (
                       SELECT 1 FROM orders o
                       JOIN payments p ON p.order_id = o.id AND p.status = 'succeeded'
                       WHERE o.user_id = t.user_id AND o.status = 'paid'
                         AND o.paid_at >= t.created_at AND o.paid_at < $2
                   ) AS paid
            FROM first_touch t
        )
        SELECT source, COUNT(*) AS entrants, COUNT(*) FILTER (WHERE paid) AS payers
        FROM cohort GROUP BY source ORDER BY entrants DESC, source
        """,
        start, end, *ids,
    )
    legacy = ClubReportDailyCollector(pool)
    return {
        "report_day": start.date().isoformat(),
        "active_users": activity["dau"],
        "mau": activity["mau"],
        "dau_old": activity["dau_old"],
        "mau_old": activity["mau_old"],
        "monthly_revenue": await legacy.get_monthly_revenue_paced(),
        "sources": [dict(row) for row in sources],
        "paid_orders": await legacy.get_paid_orders_yesterday(),
        "total_users": await legacy.get_total_users(),
        "new_users": await legacy.get_new_users_yesterday(),
        "pending_orders": await legacy.get_pending_orders_yesterday(),
        "month_paid_orders": await legacy.get_paid_orders_month(),
        "month_total_amount": await legacy.get_total_amount_month(),
        "active_licenses": await legacy.get_active_licenses_count(),
        "users_expired": await legacy.get_users_with_expired_license(),
    }


def format_club_stats(metrics):
    day = datetime.fromisoformat(metrics["report_day"]).strftime("%d.%m.%Y")
    revenue = f"{metrics['paid_orders']['total_amount']:,.0f}".replace(",", " ")
    def audience(total, returning):
        share = f"{100 * returning / total:.1f}".rstrip("0").rstrip(".").replace(".", ",") + "%" if total else "—"
        return f"{total} ({share})"

    lines = [
        "–––––––––––––––––––",
        f"<b>Клуб · {day}</b>",
        "",
        f"Личные сообщения · DAU {audience(metrics['active_users'], metrics['dau_old'])} · "
        f"MAU {audience(metrics['mau'], metrics['mau_old'])}",
        "",
        f"Выручка за день — {revenue} ₽",
        format_club_revenue(metrics["monthly_revenue"]),
        "",
        "<b>Откуда пришли в клуб → оплатили до конца дня</b>",
        "",
    ]
    for row in metrics["sources"]:
        entrants, payers = row["entrants"], row["payers"]
        pct = f"{100 * payers / entrants:.1f}".replace(".", ",")
        lines.append(f"{escape(row['source'])} · {entrants} → {payers} ({pct}%)")
    if not metrics["sources"]:
        lines.append("За день отслеженных переходов не было.")
    return "\n".join(lines)
