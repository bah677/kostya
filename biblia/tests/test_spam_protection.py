"""Abuse regression: paid work stays bounded and other users keep running."""

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramForbiddenError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update, User, Voice

from bot.base_app import TelegramBotApp
from bot.middleware.spam_protection import SpamProtectionMiddleware
from bot.services.spam_guard import SpamGuard


def incoming(uid=10, *, text='question', mid=1, voice=None):
    return Message(message_id=mid, date=datetime.now(timezone.utc),
                   chat=Chat(id=uid, type='private'),
                   from_user=User(id=uid, is_bot=False, first_name='User'),
                   text=text, voice=voice)


class GuardLimits(unittest.TestCase):
    def test_thousand_identical_messages_admit_only_one(self):
        guard = SpamGuard(clock=lambda: 100)
        results = [guard.admit(1, '  Один   ВОПРОС  ') for _ in range(1000)]
        self.assertEqual(results.count('accepted'), 1)
        self.assertTrue(guard.blocked(1))
        self.assertEqual(guard.admit(2, 'другой вопрос'), 'accepted')

    def test_burst_resumes_and_notice_is_not_spammed(self):
        now = [100.0]
        guard = SpamGuard(clock=lambda: now[0])
        for i in range(8):
            self.assertEqual(guard.admit(1, str(i)), 'accepted')
        self.assertEqual(guard.admit(1, 'overflow'), 'limited')
        self.assertTrue(guard.should_notify(1))
        self.assertFalse(guard.should_notify(1))
        now[0] += 61
        self.assertEqual(guard.admit(1, 'new question'), 'accepted')

    def test_hourly_and_daily_budgets(self):
        now = [10000.0]
        guard = SpamGuard(clock=lambda: now[0])
        for i in range(60):
            self.assertEqual(guard.admit(1, str(i)), 'accepted')
            now[0] += 10
        self.assertEqual(guard.admit(1, 'hour overflow'), 'limited')
        for batch in range(3):
            now[0] += 3700
            for i in range(30):
                self.assertEqual(guard.admit(1, f'{batch}-{i}'), 'accepted')
                now[0] += 10
        self.assertEqual(guard.admit(1, 'day overflow'), 'limited')
        now[0] += 86401
        self.assertEqual(guard.admit(1, 'next day'), 'accepted')


class MiddlewareProtection(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = SimpleNamespace(
            _requests_by_user={},
            spam_guard=SpamGuard(), stop_user_processing=AsyncMock(return_value=3),
            user_storage=SimpleNamespace(is_user_banned=AsyncMock(return_value=False),
                is_telegram_admin_id=AsyncMock(return_value=False),
                block_user_for_spam=AsyncMock(return_value=True)))
        self.middleware = SpamProtectionMiddleware(self.app)
        self.handler = AsyncMock()

    async def test_ban_covers_paid_public_commands_and_callbacks(self):
        self.app.user_storage.is_user_banned.return_value = True
        for i, text in enumerate(['/prayer', '/challenge']):
            await self.middleware(self.handler, Update(update_id=i, message=incoming(text=text)), {})
        cb = CallbackQuery(id='cb', from_user=incoming().from_user, chat_instance='x',
                           message=incoming(), data='prayer_start')
        with patch.object(CallbackQuery, 'answer', new_callable=AsyncMock):
            await self.middleware(self.handler, Update(update_id=3, callback_query=cb), {})
        self.handler.assert_not_awaited()

    async def test_repeated_voice_is_rejected_before_transcription(self):
        for i in range(2):
            voice = Voice(file_id=f'id-{i}', file_unique_id='same-recording', duration=2)
            await self.middleware(self.handler, Update(update_id=i,
                message=incoming(text=None, mid=i+1, voice=voice)), {})
        self.handler.assert_awaited_once()

    async def test_callback_burst_cannot_bypass_rate_limit(self):
        msg = incoming()
        with patch.object(Message, 'answer', new_callable=AsyncMock):
            for i in range(50):
                cb = CallbackQuery(id=str(i), from_user=msg.from_user, chat_instance='x',
                                   message=msg, data='prayer_start')
                with patch.object(CallbackQuery, 'answer', new_callable=AsyncMock):
                    await self.middleware(self.handler, Update(update_id=i, callback_query=cb), {})
        self.assertEqual(self.handler.await_count, 8)
        self.assertGreater(self.app.stop_user_processing.await_count, 0)

    async def test_only_admin_can_stop_another_user(self):
        with patch('bot.middleware.spam_protection.config', SimpleNamespace(SUPER_ADMIN_ID=99)):
            await self.middleware(self.handler, Update(update_id=1,
                message=incoming(text='/spam_stop 20')), {})
            self.app.user_storage.block_user_for_spam.assert_not_awaited()
            with patch.object(Message, 'answer', new_callable=AsyncMock):
                await self.middleware(self.handler, Update(update_id=2,
                    message=incoming(uid=99, text='/spam_stop 20')), {})
        self.app.user_storage.block_user_for_spam.assert_awaited_once_with(20)
        self.app.stop_user_processing.assert_awaited_once_with(20)


class QueueProtection(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = TelegramBotApp.__new__(TelegramBotApp)
        self.app.user_queues = {}
        self.app.user_locks = {}
        self.app.processing_users = set()
        self.app._queues_guard = asyncio.Lock()
        self.app._worker_tasks = set()
        self.app._workers_by_user = {}
        self.app._requests_by_user = {}
        self.app.spam_guard = SpamGuard()
        self.app.bot = SimpleNamespace(id=42)
        self.app.dp = SimpleNamespace(storage=MemoryStorage())
        self.app.feature_manager = None
        self.app.user_storage = SimpleNamespace(
            get_user=AsyncMock(return_value={'is_active': True, 'is_banned': False}),
            deactivate_user=AsyncMock(return_value=True))

    def payload(self, uid):
        return {'message': incoming(uid), 'processed': None, 'message_id': None}

    async def asyncTearDown(self):
        for uid in list(self.app._workers_by_user):
            await self.app.stop_user_processing(uid)

    async def test_stop_cancels_inflight_and_backlog_for_one_user_only(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()
        other = asyncio.Event()
        async def route(**kwargs):
            if kwargs['message'].from_user.id == 10:
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            else:
                other.set()
        with patch('bot.base_app.route_message_to_feature', side_effect=route):
            await self.app.add_to_queue(10, self.payload(10))
            await asyncio.wait_for(started.wait(), 1)
            await self.app.add_to_queue(10, self.payload(10))
            await self.app.add_to_queue(20, self.payload(20))
            self.assertEqual(await self.app.stop_user_processing(10), 1)
            await asyncio.wait_for(other.wait(), 1)
        self.assertTrue(cancelled.is_set())
        self.assertNotIn(10, self.app.processing_users)
        self.assertNotIn(10, self.app.user_queues)

    async def test_queue_overflow_cancels_inflight_and_pending(self):
        started = asyncio.Event()
        async def route(**kwargs):
            started.set()
            await asyncio.Event().wait()
        with patch('bot.base_app.route_message_to_feature', side_effect=route):
            await self.app.add_to_queue(10, self.payload(10))
            await asyncio.wait_for(started.wait(), 1)
            for _ in range(3):
                self.assertTrue(await self.app.add_to_queue(10, self.payload(10)))
            self.assertFalse(await self.app.add_to_queue(10, self.payload(10)))
        self.assertTrue(self.app.spam_guard.blocked(10))
        self.assertNotIn(10, self.app.user_queues)

    async def test_banned_backlog_never_calls_model(self):
        self.app.user_storage.get_user.return_value = {'is_banned': True, 'is_active': True}
        with patch('bot.base_app.route_message_to_feature', new_callable=AsyncMock) as route:
            await self.app.add_to_queue(10, self.payload(10))
            await asyncio.gather(*list(self.app._worker_tasks))
            route.assert_not_awaited()

    async def test_telegram_block_discards_rest_of_queue(self):
        error = TelegramForbiddenError(SendMessage(chat_id=10, text='x'), 'bot was blocked')
        with patch('bot.base_app.route_message_to_feature', new_callable=AsyncMock, side_effect=error) as route:
            for _ in range(3):
                await self.app.add_to_queue(10, self.payload(10))
            await asyncio.gather(*list(self.app._worker_tasks))
            route.assert_awaited_once()
        self.app.user_storage.deactivate_user.assert_awaited_once_with(10)
        self.assertNotIn(10, self.app.user_queues)

    async def test_stop_before_worker_starts_does_not_leave_stuck_user(self):
        await self.app.add_to_queue(10, self.payload(10))
        await self.app.stop_user_processing(10)
        self.assertNotIn(10, self.app.processing_users)
        self.assertNotIn(10, self.app.user_queues)

    async def test_stop_also_cancels_direct_paid_callback(self):
        started = asyncio.Event()
        async def paid_callback():
            self.app._requests_by_user[10] = {asyncio.current_task()}
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.app._requests_by_user.pop(10, None)
        task = asyncio.create_task(paid_callback())
        await asyncio.wait_for(started.wait(), 1)
        await self.app.stop_user_processing(10)
        self.assertTrue(task.cancelled())
        self.assertNotIn(10, self.app._requests_by_user)


if __name__ == '__main__':
    unittest.main()
