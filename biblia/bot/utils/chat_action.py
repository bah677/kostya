"""Typing is best effort: a failed indicator must not lose the actual reply."""

import logging

from aiogram.exceptions import TelegramAPIError
from aiogram.utils.chat_action import ChatActionSender

logger = logging.getLogger(__name__)


class SafeChatActionSender(ChatActionSender):
    async def _worker(self) -> None:
        try:
            await super()._worker()
        except TelegramAPIError as exc:
            logger.warning("Typing indicator unavailable: %s", exc)
