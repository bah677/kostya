import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from config import _web_model
from llm.clients import LlmHub, LlmResult


class ProviderRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_deprecated_search_configuration_is_migrated(self):
        with patch.dict('os.environ', {'OPENAI_WEB_MODEL': 'gpt-4o-mini-search-preview'}):
            self.assertEqual(_web_model(), 'gpt-5-search-api')

    async def test_verification_failure_uses_openai_and_keeps_reason(self):
        class VerificationError(Exception):
            status_code = 403
        hub = LlmHub.__new__(LlmHub)
        hub.cfg = SimpleNamespace(OPENAI_STRONG_MODEL='test')
        hub._openai = object()
        hub._claude = AsyncMock(side_effect=VerificationError('verification_required'))
        hub._openai_compat = AsyncMock(return_value=LlmResult(text='answer', provider='openai', model='test'))
        res = await hub.chat(provider='anthropic', model='unavailable', system='s', user='u')
        self.assertTrue(res.ok)
        self.assertEqual(res.provider, 'openai')
        self.assertIn('verification_required', res.error)
        hub._openai_compat.assert_awaited_once()

    async def test_web_model_mapping_reaches_api(self):
        hub = LlmHub.__new__(LlmHub)
        hub.cfg = SimpleNamespace(OPENAI_WEB_MODEL='gpt-4o-mini-search-preview')
        create = AsyncMock(return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='sources'))], usage=None))
        hub._openai = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        res = await hub.web_research('query')
        self.assertTrue(res.has_web)
        self.assertEqual(create.await_args.kwargs['model'], 'gpt-5-search-api')


if __name__ == '__main__':
    unittest.main()
