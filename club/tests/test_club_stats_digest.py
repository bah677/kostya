from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bot.features import admin_console


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered", [True, False])
async def test_midnight_sends_one_numeric_report_and_records_delivery(delivered):
    feature = admin_console.AdminConsoleFeature(MagicMock())
    feature._bot = MagicMock()
    feature._save_report_snapshot = AsyncMock()
    metrics = {
        "report_day": "2026-12-04",
        "active_users": 18,
        "mau": 574,
        "dau_old": 13,
        "mau_old": 255,
        "monthly_revenue": [{"month": "2026-12", "is_current_month": True, "cmp_day": 4,
                             "total_amount": 21790.0, "partial_amount": 21790, "orders_count": 11,
                             "delta_amount": None}],
        "paid_orders": {"total_amount": 14590},
        "sources": [{"source": "Проект", "entrants": 5, "payers": 1}],
    }
    with (
        patch.object(admin_console, "admin_channel_chat_id", return_value=-100),
        patch.object(admin_console, "config", SimpleNamespace(CLUB_REPORT_THREAD_ID=436)),
        patch.object(admin_console, "collect_club_stats", new=AsyncMock(return_value=metrics)),
        patch.object(admin_console, "send_admin_html_message", new=AsyncMock(return_value=delivered)) as send,
    ):
        await feature._club_report_scheduled_tick()

    send.assert_awaited_once()
    assert send.await_args.kwargs["thread_id"] == 436
    text = send.await_args.args[1]
    assert "2026-12 ██████████" in text
    assert "Всего за всё время · 21 790 ₽" in text
    assert "DAU 18 (72,2%)" in text
    assert "5 → 1 (20,0%)" in text
    assert "14 590 ₽" in text
    assert len(text) < 3800
    if delivered:
        feature._save_report_snapshot.assert_awaited_once_with(
            metrics=metrics, report_html=text, source="cron_digest"
        )
    else:
        feature._save_report_snapshot.assert_not_awaited()
