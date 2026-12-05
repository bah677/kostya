"""Ежедневный отчёт Biblia в админскую группу (00:01 Europe/Moscow)
и /report (вчера), /report_today (сегодня до сейчас) в личку админам.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatType, ParseMode
from aiogram.filters import Command
from aiogram.types import Message
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from bot.admin_guard import is_telegram_admin
from bot.features.base import BaseFeature
from bot.services.biblia_daily_report import BibliaDailyReportCollector, format_donation_histogram
from bot.utils.admin_channel import send_admin_html_message
from config import config

logger = logging.getLogger(__name__)

_MSK = ZoneInfo("Europe/Moscow")


class DailyAdminReportFeature(BaseFeature):
    name = "daily_admin_report"

    def __init__(self, user_storage) -> None:
        super().__init__()
        self.user_storage = user_storage
        self.scheduler = AsyncIOScheduler()
        self._bot: Optional[Bot] = None

    def set_bot(self, telegram_app) -> None:
        self._bot = telegram_app.bot if telegram_app else None

    def register_handlers(self, dp: Dispatcher) -> None:
        dp.message.register(
            self._cmd_report,
            F.chat.type == ChatType.PRIVATE,
            Command("report"),
        )
        dp.message.register(
            self._cmd_report_today,
            F.chat.type == ChatType.PRIVATE,
            Command("report_today"),
        )

    async def initialize(self) -> None:
        for sched_logger in (
            "apscheduler",
            "apscheduler.scheduler",
            "apscheduler.executors.default",
        ):
            logging.getLogger(sched_logger).setLevel(logging.WARNING)

        if not config.ADMIN_CHANNEL_ID:
            logger.warning(
                "[%s] Cron пропущен: ADMIN_CHANNEL_ID не задан",
                self.name,
            )
        elif self.user_storage.pool is None:
            logger.warning("[%s] Cron пропущен: пул БД не открыт", self.name)
        else:
            if not self.scheduler.running:
                self.scheduler.start()

            self.scheduler.add_job(
                self._send_scheduled_report,
                CronTrigger(hour=0, minute=1, timezone="Europe/Moscow"),
                id="biblia_daily_admin_report",
                replace_existing=True,
                misfire_grace_time=3600,
                coalesce=True,
                max_instances=1,
            )
            logger.info(
                "[%s] Отчёт запланирован на 00:01 Europe/Moscow → thread_id=%s",
                self.name,
                config.BIBLIA_REPORT_THREAD_ID or "(general)",
            )
            # гарантируем таблицу снапшотов (бот — владелец)
            try:
                from bot.services.metrics_snapshot_storage import MetricsSnapshotStorage

                await MetricsSnapshotStorage(self.user_storage.pool).ensure_schema()
            except Exception as e:
                logger.warning("[%s] ensure metric snapshots: %s", self.name, e)
            asyncio.create_task(self._maybe_catch_up_missed_report())

    async def teardown(self) -> None:
        try:
            if self.scheduler.running:
                self.scheduler.shutdown(wait=False)
        except Exception as e:
            logger.warning("[%s] scheduler shutdown: %s", self.name, e)

    async def _require_admin_pool(self, message: Message) -> bool:
        uid = message.from_user.id if message.from_user else None
        if uid is None or not await is_telegram_admin(self.user_storage, uid):
            await message.reply(
                "⛔ Нет доступа. Telegram ID должен быть в таблице <code>admins</code>.",
                parse_mode=ParseMode.HTML,
            )
            return False
        if self.user_storage.pool is None:
            await message.reply("❌ База данных недоступна.")
            return False
        return True

    async def _cmd_report(self, message: Message) -> None:
        if not await self._require_admin_pool(message):
            return
        uid = message.from_user.id if message.from_user else 0
        wait_msg = await message.reply("⏳ Собираю отчёт за вчера…")
        try:
            report_html = await self.build_report_html(save_snapshot=False)
            await wait_msg.edit_text(
                report_html,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except Exception as e:
            logger.error("[%s] /report failed for uid=%s: %s", self.name, uid, e, exc_info=True)
            await wait_msg.edit_text("❌ Не удалось собрать отчёт. Смотрите логи бота.")

    async def _cmd_report_today(self, message: Message) -> None:
        if not await self._require_admin_pool(message):
            return
        uid = message.from_user.id if message.from_user else 0
        wait_msg = await message.reply("⏳ Собираю оперативный отчёт за сегодня…")
        try:
            report_html = await self.build_report_html(
                save_snapshot=False,
                as_of=datetime.now(_MSK),
            )
            await wait_msg.edit_text(
                report_html,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except Exception as e:
            logger.error(
                "[%s] /report_today failed for uid=%s: %s",
                self.name,
                uid,
                e,
                exc_info=True,
            )
            await wait_msg.edit_text("❌ Не удалось собрать отчёт. Смотрите логи бота.")

    async def build_report_html(
        self,
        *,
        save_snapshot: bool = True,
        as_of: Optional[datetime] = None,
        compact: bool = False,
    ) -> str:
        if self.user_storage.pool is None:
            raise RuntimeError("DB pool is not available")
        collector = BibliaDailyReportCollector(self.user_storage.pool)
        metrics = await collector.get_all_metrics(
            save_snapshot=save_snapshot,
            compact=compact,
            as_of=as_of,
        )
        if compact:
            day = datetime.fromisoformat(metrics["report_day"]).date()

            def audience(key):
                count = f"{metrics[key]:,}".replace(",", " ")
                share = f"{metrics[key + '_returning_pct']:g}".replace(".", ",") + "%" if metrics[key] else "—"
                return f"{key.upper()} {count} ({share})"

            donations = f"{metrics['donations_yesterday']:,.0f}".replace(",", " ")
            return (
                f"–––––––––––––––––––\n<b>БиблияБот · {day:%d.%m.%Y}</b>\n"
                f"{audience('dau')} · {audience('mau')}\n\n"
                f"Пожертвования за день — {donations} ₽\n"
                + format_donation_histogram(metrics["donations_revenue_by_month"], day)
            )
        return BibliaDailyReportCollector.format_report(metrics)

    async def _send_scheduled_report(self) -> None:
        try:
            await self.send_report()
        except asyncio.CancelledError:
            logger.warning("[%s] Cron-отчёт прерван (остановка/рестарт процесса)", self.name)
        except Exception as e:
            logger.error("[%s] Ошибка cron-отчёта: %s", self.name, e, exc_info=True)

    async def _maybe_catch_up_missed_report(self) -> None:
        """Если рестарт сразу после 00:01 оборвал cron — досылаем отчёт за вчера."""
        try:
            now = datetime.now(_MSK)
            if (now.hour, now.minute) < (0, 1):
                return
            if now.hour >= 4:
                return
            yesterday = now.date() - timedelta(days=1)
            from bot.services.metrics_snapshot_storage import MetricsSnapshotStorage

            snap = await MetricsSnapshotStorage(self.user_storage.pool).get_snapshot(yesterday)
            if snap:
                return
            logger.warning(
                "[%s] Нет снимка отчёта за %s — догоняем cron",
                self.name,
                yesterday,
            )
            await self.send_report()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[%s] Catch-up daily report failed", self.name)

    async def send_report(self, *, thread_id: Optional[int] = None) -> bool:
        if not config.ADMIN_CHANNEL_ID:
            logger.warning("[%s] ADMIN_CHANNEL_ID не задан", self.name)
            return False
        if self._bot is None:
            logger.warning("[%s] Бот не привязан (set_bot)", self.name)
            return False
        if self.user_storage.pool is None:
            logger.warning("[%s] Пул БД недоступен", self.name)
            return False

        report_html = await self.build_report_html(save_snapshot=True, compact=True)

        resolved_thread = thread_id
        if resolved_thread is None:
            resolved_thread = config.BIBLIA_REPORT_THREAD_ID

        ok = await send_admin_html_message(
            self._bot,
            report_html,
            thread_id=resolved_thread if resolved_thread and resolved_thread > 0 else None,
        )
        if not ok:
            logger.error("[%s] Не удалось отправить ежедневный отчёт", self.name)
            return False
        logger.info(
            "[%s] Ежедневный отчёт отправлен (thread_id=%s)",
            self.name,
            resolved_thread or "(general)",
        )
        return True
