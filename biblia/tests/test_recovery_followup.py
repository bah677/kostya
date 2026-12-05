"""Regression tests for concrete failures observed November 15."""

from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.methods import SendMessage
from aiogram.types import Message

from bot.features.messaging import MessagingFeature
from bot.features.background_jobs import BackgroundJobsFeature
from bot.features.scripture_messaging import ScriptureMessagingFeature
from bot.features.scripture_challenge import ScriptureChallengeFeature
from bot.handlers.messages import MessageHandlers
from bot.media_processing.models import MediaType, ProcessedMedia
from bot.services.scripture_challenge_service import ScriptureChallengeService
from bot.utils.admin_channel import _send_admin_chunk_main_bot
from test_spam_protection import incoming


class RecoveryFollowup(unittest.IsolatedAsyncioTestCase):
    async def test_banned_user_is_not_retried_by_background_jobs(self):
        client = SimpleNamespace(run=AsyncMock())
        storage = SimpleNamespace(
            fail_stale_pending_replies=AsyncMock(return_value=[]),
            fetch_pending_replies=AsyncMock(return_value=[{'id': 1, 'user_id': 10, 'chat_id': 10, 'text': 'spam'}]),
            get_user=AsyncMock(return_value={'is_banned': True, 'is_active': False}),
            fail_pending_reply=AsyncMock(),
            fetch_due_second_prayer_nudges=AsyncMock(return_value=[{'user_id': 10}]),
            count_sent_prayer_voices=AsyncMock(), delete_second_prayer_nudge=AsyncMock())
        feature = BackgroundJobsFeature(storage)
        feature.bot = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()),
            feature_manager=SimpleNamespace(get_optional=lambda _: SimpleNamespace(agents_client=client)))
        with patch('bot.features.background_jobs.background_jobs_paused', return_value=False):
            await feature._run_pending_replies()
            await feature._run_second_prayer_nudges()
        client.run.assert_not_awaited()
        storage.count_sent_prayer_voices.assert_not_awaited()
        storage.fail_pending_reply.assert_awaited_once_with(1, error='recipient_inactive_or_banned')

    async def test_block_is_not_counted_as_provider_outage_or_retried(self):
        feature = MessagingFeature.__new__(MessagingFeature)
        feature.bot = None
        feature._get_agent_response_with_retries = AsyncMock(return_value=('answer', {}))
        bad = TelegramForbiddenError(SendMessage(chat_id=10, text='x'), 'blocked')
        feature._send_to_user = AsyncMock(side_effect=bad)
        feature._notify_user_stub = AsyncMock()
        with patch('bot.features.messaging._record_dialog_outcome') as record:
            with self.assertRaises(TelegramForbiddenError):
                await feature.handle_chat_message(incoming(), None, 'question')
        record.assert_not_called()
        feature._notify_user_stub.assert_not_awaited()

    async def test_scripture_success_runs_background_recovery(self):
        feature = ScriptureMessagingFeature.__new__(ScriptureMessagingFeature)
        feature.agents_client = None
        feature.user_storage = None
        feature._reply_html = AsyncMock()
        feature._maybe_clear_mass_failure = AsyncMock()
        with patch('bot.features.scripture_messaging.normalize_llm_reply_for_telegram_async', new_callable=AsyncMock, return_value='answer'), \
             patch('bot.features.scripture_messaging.maybe_donation_keyboard', new_callable=AsyncMock, return_value=(None, None)):
            self.assertTrue(await feature._send_to_user(incoming(), 'answer'))
        feature._maybe_clear_mass_failure.assert_awaited_once()

    async def test_scripture_send_block_propagates_to_worker(self):
        feature = ScriptureMessagingFeature.__new__(ScriptureMessagingFeature)
        feature.agents_client = None
        feature.user_storage = None
        bad = TelegramForbiddenError(SendMessage(chat_id=10, text='x'), 'blocked')
        feature._reply_html = AsyncMock(side_effect=bad)
        with patch('bot.features.scripture_messaging.normalize_llm_reply_for_telegram_async', new_callable=AsyncMock, return_value='answer'), \
             patch('bot.features.scripture_messaging.maybe_donation_keyboard', new_callable=AsyncMock, return_value=(None, None)):
            with self.assertRaises(TelegramForbiddenError):
                await feature._send_to_user(incoming(), 'answer')

    async def test_plan_produces_json_without_spending_budget_on_reasoning(self):
        service = ScriptureChallengeService.__new__(ScriptureChallengeService)
        service.agents = SimpleNamespace(complete=AsyncMock(side_effect=[
            '{"items":[{"day_number":1,"reference":"Пс 22:1","passage_text":"Господь — Пастырь мой"}]}',
            '{"approved":true}'
        ]))
        plan = await service.build_plan_with_review(user_id=10, summary='support', duration_days=1, intake_transcript=[])
        self.assertEqual(len(plan), 1)
        for call in service.agents.complete.await_args_list:
            self.assertEqual(call.kwargs['thinking'], 'disabled')
            self.assertEqual(call.kwargs['user_id'], 10)

    async def test_plan_callback_uses_owner_instead_of_bot_identity(self):
        storage = SimpleNamespace(get_scripture_challenge=AsyncMock(return_value={'user_id': 10}),
            update_scripture_challenge=AsyncMock(), cancel_scripture_challenge=AsyncMock())
        feature = ScriptureChallengeFeature(storage)
        feature.service = SimpleNamespace(build_plan_with_review=AsyncMock(return_value=None))
        state = SimpleNamespace(get_data=AsyncMock(return_value={'duration_days': 30}),
                                set_state=AsyncMock(), clear=AsyncMock())
        bot_message = SimpleNamespace(from_user=SimpleNamespace(id=42),
            answer=AsyncMock(return_value=SimpleNamespace(edit_text=AsyncMock())))
        await feature._start_planning(bot_message, state, 123)
        self.assertEqual(feature.service.build_plan_with_review.await_args.kwargs['user_id'], 10)

    async def test_failed_file_never_reaches_model_queue(self):
        for reason in ['file_too_large', 'download_failed']:
            media = ProcessedMedia(text='[failed]', media_type=MediaType.UNKNOWN,
                user_id=10, has_text=False, metadata={'error': reason})
            handler = MessageHandlers(None, None, SimpleNamespace(process_message=AsyncMock(return_value=media)), None, None)
            handler.bot = SimpleNamespace(bot=None, add_to_queue=AsyncMock())
            with patch.object(Message, 'answer', new_callable=AsyncMock) as reply:
                await handler._universal_message_handler(incoming(), SimpleNamespace(get_state=AsyncMock(return_value=None)))
                reply.assert_awaited_once()
            handler.bot.add_to_queue.assert_not_awaited()

    async def test_missing_admin_topic_is_skipped_on_following_alert(self):
        bad = TelegramBadRequest(SendMessage(chat_id=1, text='x'), 'message thread not found')
        bot = SimpleNamespace(id=12345, send_message=AsyncMock(side_effect=[bad,
            SimpleNamespace(message_id=1), SimpleNamespace(message_id=2)]))
        with patch('bot.utils.admin_channel._UNAVAILABLE_TOPICS', {}):
            for _ in range(2):
                await _send_admin_chunk_main_bot(bot, 1, 'x', thread_id=777,
                    disable_preview=True, chunk_no=1, chunk_total=1)
        self.assertEqual(bot.send_message.await_count, 3)
        self.assertNotIn('message_thread_id', bot.send_message.await_args.kwargs)


if __name__ == '__main__':
    unittest.main()
