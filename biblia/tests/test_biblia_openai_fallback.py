import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from bot.features.background_jobs import BackgroundJobsFeature
from bot.features.frequent_questions import FrequentQuestionsFeature
from bot.features.personal_prayer import PersonalPrayerFeature
from bot.services.crisis_classifier import _llm_classify
from openai_client.agents_client import AgentsClient


class PaymentRequired(Exception):
    status_code = 402


def response(text, finish="stop"):
    choice = SimpleNamespace(message=SimpleNamespace(content=text), finish_reason=finish)
    return SimpleNamespace(choices=[choice], usage=None)


class OpenAIFallback(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.storage = AsyncMock()
        self.storage.get_private_chat_history.return_value = []
        self.primary = AsyncMock()
        self.client = AgentsClient.__new__(AgentsClient)
        self.client.user_storage = self.storage
        self.client.system_prompt = "Инструкция диалога"
        self.client.client = SimpleNamespace(chat=SimpleNamespace(
            completions=SimpleNamespace(create=self.primary)))
        self.fallback = self.enterContext(patch("openai_client.agents_client._openai_completion"))
        self.enterContext(patch.dict(os.environ, {"OPENAI_API_KEY": "test", "OPENAI_CHAT_MODEL": "fallback-model"}))
        self.enterContext(patch("openai_client.agents_client._DEEPSEEK_RETRY_ATTEMPTS", 1))

    async def test_all_generation_paths_keep_prompt_and_log_actual_provider(self):
        messages = [{"role": "system", "content": "Правила"}, {"role": "user", "content": "Вопрос"}]
        for scenario, generate in [
            ("chat", lambda: self.client.run_with_fallback("Вопрос", 12)),
            ("intake", lambda: self.client.complete(
                system_prompt="Правила", user_content="Вопрос", user_id=12, thinking="enabled")),
            ("history", lambda: self.client.complete_with_messages(messages=messages, user_id=12)),
            ("html", lambda: self.client.format_reply_to_telegram_html("Вопрос", 12)),
            ("crisis", lambda: self.client.crisis_classify("Вопрос")),
        ]:
            for failure in [PaymentRequired("402"), TimeoutError(), response("  ")]:
                with self.subTest(scenario=scenario, failure=failure):
                    self.primary.side_effect = [failure]
                    self.fallback.reset_mock()
                    self.fallback.return_value = response("ok")
                    result = await generate()
                    self.assertEqual(result, ("ok", True) if scenario == "chat" else "ok")
                    self.fallback.assert_awaited_once()
                    args = self.fallback.await_args.kwargs
                    self.assertEqual(args["model"], "fallback-model")
                    self.assertEqual(args["messages"], self.primary.await_args.kwargs["messages"])
                    self.assertNotIn("extra_body", args)
                    self.assertNotIn("reasoning_effort", args)
                    self.assertEqual(self.storage.log_llm_completion_usage.await_args.kwargs["provider"], "openai")

    async def test_healthy_primary_and_failed_backup(self):
        self.primary.return_value = response("Готово")
        self.assertEqual(await self.client.run_with_fallback("Вопрос", 12), ("Готово", False))
        self.assertEqual(await self.client.complete(system_prompt="s", user_content="q", user_id=1), "Готово")
        self.fallback.assert_not_awaited()
        self.primary.side_effect = PaymentRequired()
        self.fallback.side_effect = TimeoutError()
        self.assertEqual(await self.client.run_with_fallback("Вопрос", 12), (None, True))
        self.assertIsNone(await self.client.complete(system_prompt="s", user_content="q", user_id=1))
        self.assertEqual(self.fallback.await_count, 2)

    async def test_legacy_classifier_also_uses_backup(self):
        self.primary.side_effect = PaymentRequired()
        self.fallback.return_value = response("crisis")
        raw_client = SimpleNamespace(client=self.client.client)
        self.assertEqual(await _llm_classify(raw_client, "Вопрос"), "crisis")
        self.fallback.assert_awaited_once()

    async def test_faq_and_pending_reply_deliver_fallback(self):
        self.primary.side_effect = PaymentRequired("402")
        self.fallback.return_value = response("Вот ответ")
        manager = Mock()
        manager.get_optional.return_value = SimpleNamespace(agents_client=self.client)
        faq = FrequentQuestionsFeature(manager, self.storage)
        message = SimpleNamespace(chat=SimpleNamespace(id=12), message_thread_id=None,
                                  reply=AsyncMock(), answer=AsyncMock())
        callback = SimpleNamespace(message=message, from_user=SimpleNamespace(id=12))
        await faq._run_agent_prompt(callback, "Вопрос")
        self.assertEqual(message.reply.await_args.args, ("Вот ответ",))
        message.answer.assert_not_awaited()

        jobs = BackgroundJobsFeature(self.storage)
        tg = SimpleNamespace(send_message=AsyncMock())
        jobs.bot = SimpleNamespace(bot=tg, feature_manager=manager)
        self.storage.fail_stale_pending_replies.return_value = []
        self.storage.fetch_pending_replies.return_value = [dict(id=10, user_id=12, chat_id=12, text="Вопрос")]
        self.storage.get_user.return_value = {"is_active": True}
        with patch("bot.features.background_jobs.background_jobs_paused", return_value=False):
            await jobs._run_pending_replies()
        self.assertEqual(tg.send_message.await_args.args, (12, "Вот ответ"))
        self.storage.mark_pending_reply_done.assert_awaited_once_with(10)

    async def test_prayer_reaches_delivery_with_original_context(self):
        prayer = PersonalPrayerFeature.__new__(PersonalPrayerFeature)
        prayer.agents_client = self.client
        full = "Господи, поддержи меня и мою семью сегодня. " * 4 + "Во имя Иисуса Христа, амИнь."
        self.fallback.return_value = response(full)
        self.enterContext(patch("bot.features.personal_prayer.fetch_prayer_style_examples",
                                new_callable=AsyncMock, return_value="Образец молитвы"))
        self.enterContext(patch("bot.features.personal_prayer.asyncio.sleep", new_callable=AsyncMock))
        for primary in [PaymentRequired("402"), response(""), response("Начало", "length")]:
            with self.subTest(primary=primary):
                self.primary.side_effect = primary if isinstance(primary, Exception) else None
                self.primary.return_value = primary
                self.fallback.reset_mock()
                text, _ = await prayer._compose_and_synthesize(12, ["За семью"], skip_voice=True)
                self.assertEqual(text, full)
                self.fallback.assert_awaited_once()
                prompt = self.fallback.await_args.kwargs["messages"][1]["content"]
                self.assertIn("За семью", prompt)
                self.assertIn("Образец молитвы", prompt)
