"""Behavioral regressions from the November production log audit (no network)."""
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.methods import SendMessage
from bot.features.messaging import MessagingFeature
from bot.features.scripture_challenge_scheduler import ScriptureChallengeSchedulerFeature
from bot.services.biblia_daily_report import BibliaDailyReportCollector
from bot.utils.admin_channel import _send_admin_chunk_main_bot
from bot.utils.chat_action import SafeChatActionSender
from openai_client.agents_client import AgentsClient


class AuditRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_missing_topic_falls_back_to_general(self):
        bad = TelegramBadRequest(SendMessage(chat_id=1, text='x'), 'message thread not found')
        bot = SimpleNamespace(send_message=AsyncMock(side_effect=[bad, SimpleNamespace(message_id=5)]))
        result = await _send_admin_chunk_main_bot(bot, 1, 'x', thread_id=10,
                     disable_preview=True, chunk_no=1, chunk_total=1)
        self.assertEqual(result, 5)
        self.assertEqual(bot.send_message.await_args_list[0].kwargs['message_thread_id'], 10)
        self.assertNotIn('message_thread_id', bot.send_message.await_args_list[1].kwargs)

    async def test_transient_send_failure_does_not_duplicate(self):
        bot = SimpleNamespace(send_message=AsyncMock(side_effect=TimeoutError('timeout')))
        result = await _send_admin_chunk_main_bot(bot, 1, 'x', thread_id=10,
                     disable_preview=True, chunk_no=1, chunk_total=1)
        self.assertIsNone(result)
        self.assertEqual(bot.send_message.await_count, 1)

    async def test_blocked_challenge_is_deactivated_and_others_continue(self):
        bad = TelegramForbiddenError(SendMessage(chat_id=1, text='x'), 'bot was blocked by the user')
        storage = SimpleNamespace(
            list_challenges_due_delivery=AsyncMock(return_value=[{'id': 1, 'user_id': 10}, {'id': 2, 'user_id': 20}]),
            deactivate_user=AsyncMock(return_value=True))
        challenge = SimpleNamespace(send_daily_passage=AsyncMock(side_effect=[bad, None]))
        feature = ScriptureChallengeSchedulerFeature(storage, challenge)
        await feature._process_due_deliveries()
        storage.deactivate_user.assert_awaited_once_with(10)
        self.assertEqual(challenge.send_daily_passage.await_count, 2)

    async def test_temporary_delivery_error_does_not_deactivate(self):
        storage = SimpleNamespace(list_challenges_due_delivery=AsyncMock(return_value=[{'id': 1, 'user_id': 10}]), deactivate_user=AsyncMock())
        feature = ScriptureChallengeSchedulerFeature(storage, SimpleNamespace(send_daily_passage=AsyncMock(side_effect=TimeoutError())))
        await feature._process_due_deliveries()
        storage.deactivate_user.assert_not_awaited()

    async def test_billing_failure_goes_directly_to_openai(self):
        feature = MessagingFeature.__new__(MessagingFeature)
        feature.agents_client = SimpleNamespace(last_chat_error='api_error', last_chat_error_detail='402 Insufficient Balance', last_chat_finish_reason=None)
        feature._get_agent_response = AsyncMock(side_effect=[None, 'answer'])
        feature._notify_balance = AsyncMock()
        with patch('bot.features.messaging.asyncio.sleep', new_callable=AsyncMock) as sleep:
            text, meta = await feature._get_agent_response_with_retries(1, 'question')
        self.assertEqual(text, 'answer')
        self.assertTrue(meta['via_openai_fallback'])
        self.assertEqual(feature._get_agent_response.await_count, 2)
        self.assertTrue(feature._get_agent_response.await_args_list[1].kwargs['prefer_openai'])
        sleep.assert_not_awaited()

    async def test_report_sources_uses_existing_pool(self):
        conn = SimpleNamespace(fetch=AsyncMock(return_value=[{'src': 'yt', 'people': 3}]))
        @asynccontextmanager
        async def acquire():
            yield conn
        collector = BibliaDailyReportCollector(SimpleNamespace(acquire=acquire))
        self.assertEqual(await collector.get_start_sources_30d(), [('yt', 3)])

    async def test_typing_error_is_consumed(self):
        bad = TelegramBadRequest(SendMessage(chat_id=1, text='x'), 'chat not found')
        sender = SafeChatActionSender.__new__(SafeChatActionSender)
        with patch('aiogram.utils.chat_action.ChatActionSender._worker', new_callable=AsyncMock, side_effect=bad):
            await sender._worker()

    async def test_permanent_complete_failure_has_explicit_finish_reason(self):
        class PaymentError(Exception):
            status_code = 402
        client = AgentsClient.__new__(AgentsClient)
        client.user_storage = AsyncMock()
        client.CHAT_MODEL = 'test'
        client.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(side_effect=PaymentError('balance')))))
        with patch('openai_client.agents_client._openai_completion', side_effect=TimeoutError()) as fallback:
            result = await client.complete_ex(system_prompt='x', user_content='x', user_id=1)
        fallback.assert_awaited_once()
        self.assertIsNone(result.text)
        self.assertEqual(result.finish_reason, 'api_error')


if __name__ == '__main__':
    unittest.main()
