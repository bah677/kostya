"""Ангельские продления и остаток по оплаченному заказу."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from bot.services.angel_pool_service import AngelPoolCandidate, pick_angel_pool_winners


ANGEL_POOL_ELIGIBLE_LICENSE_TYPES = ("subscription", "admin_grant", "bonus", "bonus_extension")


@dataclass
class AngelGrantBatch:
    target: int
    previous: list[int]
    granted: dict[int, datetime]


async def grant_angel_extensions(conn, order_id: int, payment_id: int) -> AngelGrantBatch | None:
    """Вызывается в транзакции. Блокировка заказа сериализует выдачу и повторные вызовы."""
    order = await conn.fetchrow(
        """
        SELECT o.user_id, o.angel_pool_slots, t.duration_days,
               o.angel_pool_retry_at IS NULL AS unscheduled,
               o.angel_pool_retry_at > now() AS too_early,
               o.angel_pool_retry_at > o.paid_at AS retry
        FROM orders o
        JOIN payments p ON p.order_id = o.id AND p.id = $2 AND p.status = 'succeeded'
        JOIN tariffs t ON t.id = o.tariff_id
        WHERE o.id = $1 AND o.is_angel_pool AND o.status = 'paid'
        FOR UPDATE OF o
        """, order_id, payment_id,
    )
    if not order or order["too_early"]:
        return None

    previous = [r["recipient_user_id"] for r in await conn.fetch(
        "SELECT recipient_user_id FROM angel_pool_recipients WHERE order_id = $1 ORDER BY id",
        order_id,
    )]
    if previous and order["unscheduled"]:
        return None  # Завершённый или архивный заказ.
    target = order["angel_pool_slots"]
    remaining = target - len(previous)
    if remaining <= 0:
        await conn.execute("UPDATE orders SET angel_pool_retry_at = NULL WHERE id = $1", order_id)
        return None

    rows = await conn.fetch(
        """
        SELECT l.user_id,
               ceil(extract(epoch FROM (l.expires_at - localtimestamp)) / 259200)::int AS window_no,
               (SELECT count(*) FROM angel_pool_recipients r WHERE r.recipient_user_id = l.user_id) AS wins
        FROM license l JOIN users u USING (user_id)
        WHERE l.status = 'active' AND l.expires_at > localtimestamp
          AND u.is_active AND l.license_type = ANY($1::text[])
          AND l.user_id <> $2 AND l.user_id <> ALL($3::bigint[])
        ORDER BY l.user_id FOR UPDATE OF l
        """, list(ANGEL_POOL_ELIGIBLE_LICENSE_TYPES), order["user_id"], previous,
    )
    winners = pick_angel_pool_winners(
        [AngelPoolCandidate(r["user_id"], r["window_no"]) for r in rows],
        remaining, {r["user_id"]: r["wins"] for r in rows},
    )
    granted = {}
    if winners:
        updated = await conn.fetch(
            """
            UPDATE license
            SET expires_at = expires_at + $2::int * interval '1 day',
                license_type = 'subscription', payment_id = $3, updated_at = now()
            WHERE user_id = ANY($1::bigint[])
            RETURNING user_id, expires_at
            """, winners, order["duration_days"], order_id,
        )
        granted = {r["user_id"]: r["expires_at"] for r in updated}
        await conn.executemany(
            """
            INSERT INTO license_history
                (user_id, previous_expires_at, new_expires_at, source, order_id, payment_id, meta)
            VALUES ($1, ($2::timestamp - $3::int * interval '1 day')::timestamptz,
                    $2::timestamp::timestamptz, 'angel_pool', $4, $5,
                    '{"license_type":"subscription","origin":null}'::jsonb)
            """,
            [(uid, expiry, order["duration_days"], order_id, payment_id) for uid, expiry in granted.items()],
        )
        await conn.executemany(
            """INSERT INTO angel_pool_recipients (order_id, payment_id, donor_user_id, recipient_user_id)
               VALUES ($1, $2, $3, $4)""",
            [(order_id, payment_id, order["user_id"], uid) for uid in granted],
        )

    await conn.execute(
        """UPDATE orders SET angel_pool_retry_at =
               CASE WHEN $2::boolean THEN now() + interval '1 hour' ELSE NULL END
           WHERE id = $1""",
        order_id, len(granted) < remaining,
    )
    if not granted and order["retry"]:
        return None
    return AngelGrantBatch(target, previous, granted)


class AngelPoolMixin:
    async def grant_angel_pool_order(self, order_id: int, payment_id: int):
        async with self.get_connection() as conn, conn.transaction():
            return await grant_angel_extensions(conn, order_id, payment_id)

    async def due_angel_pool_payments(self) -> list[int]:
        async with self.get_connection() as conn:
            rows = await conn.fetch(
                """SELECT DISTINCT ON (o.angel_pool_retry_at, o.id) p.id
                   FROM orders o JOIN payments p ON p.order_id = o.id
                   WHERE o.is_angel_pool AND o.status = 'paid' AND p.status = 'succeeded'
                     AND o.angel_pool_retry_at <= now() AND o.paid_at < now() - interval '2 minutes'
                   ORDER BY o.angel_pool_retry_at, o.id, p.id LIMIT 50"""
            )
            return [r["id"] for r in rows]
