"""Private-chat abuse guard, including commands and expensive callbacks."""

import asyncio
import logging

from aiogram import BaseMiddleware
from aiogram.enums import ChatType
from aiogram.types import Update

from config import config
from bot.services.spam_guard import SPAM_NOTICE

logger = logging.getLogger(__name__)


class SpamProtectionMiddleware(BaseMiddleware):
    def __init__(self, app):
        self.app = app
        self.guard = app.spam_guard

    async def __call__(self, handler, event: Update, data):
        callback = event.callback_query
        message = event.message or event.edited_message
        sender = callback.from_user if callback else (message.from_user if message else None)
        chat = callback.message.chat if callback and callback.message else (message.chat if message else None)
        if not sender or not chat or chat.type != ChatType.PRIVATE:
            return await handler(event, data)
        uid = sender.id
        text = (message.text or '') if message else ''
        command = text.split(maxsplit=1)[0].split('@')[0] if text else ''
        if command == '/spam_stop':
            allowed = uid == config.SUPER_ADMIN_ID or await self.app.user_storage.is_telegram_admin_id(uid)
            if not allowed:
                return
            parts = text.split()
            if len(parts) != 2 or not parts[1].isdigit() or int(parts[1]) <= 0:
                await message.answer('Использование: /spam_stop ID')
                return
            target = int(parts[1])
            if target == config.SUPER_ADMIN_ID or await self.app.user_storage.is_telegram_admin_id(target):
                await message.answer('Администратора этой командой блокировать нельзя.')
                return
            if not await self.app.user_storage.block_user_for_spam(target):
                await message.answer('Не удалось заблокировать пользователя. Проверьте ID и журнал ошибок.')
                return
            self.guard.suspend(target, seconds=float('inf'))
            dropped = await self.app.stop_user_processing(target)
            logger.warning('Operator stopped spam admin=%s target=%s dropped=%s', uid, target, dropped)
            await message.answer(f'Пользователь {target} заблокирован. Очередь очищена: {dropped}. Текущая обработка отменена.')
            return

        fingerprint = ''
        if message:
            # Commands and navigation can legitimately repeat. Media duplicates
            # use Telegram's stable identifier and are rejected before Whisper.
            if not text.startswith('/'):
                fingerprint = text or message.caption or ''
            for kind in ('voice', 'audio', 'video', 'video_note', 'document', 'sticker'):
                media = getattr(message, kind, None)
                if media:
                    fingerprint += f' {kind}:{media.file_unique_id}'
            if message.photo:
                fingerprint += f' photo:{message.photo[-1].file_unique_id}'
        decision = self.guard.admit(uid, fingerprint)
        if decision != 'accepted':
            if decision == 'limited':
                await self.app.stop_user_processing(uid)
                if self.guard.should_notify(uid):
                    logger.warning('Anti-spam cooldown user=%s; queued work cancelled', uid)
                    try:
                        if callback:
                            await callback.answer(SPAM_NOTICE)
                        elif message:
                            await message.answer(SPAM_NOTICE)
                    except Exception:
                        pass
            elif callback:
                await callback.answer()
            return
        # Check before public commands too: /prayer and /challenge spend money.
        if await self.app.user_storage.is_user_banned(uid):
            await self.app.stop_user_processing(uid)
            if callback:
                await callback.answer()
            return
        active = self.app._requests_by_user.setdefault(uid, set())
        if callback and active:
            await callback.answer('Дождитесь завершения предыдущего запроса.')
            return
        task = asyncio.current_task()
        active.add(task)
        try:
            return await handler(event, data)
        finally:
            active.discard(task)
            if not active:
                self.app._requests_by_user.pop(uid, None)
