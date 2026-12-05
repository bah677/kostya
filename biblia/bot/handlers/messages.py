"""
Обработчик всех входящих сообщений с медиапроцессором.
"""

import logging
import asyncio
from typing import Optional

from aiogram import Dispatcher, F
from aiogram.enums import ChatType
from aiogram.types import Message, CallbackQuery
from aiogram.fsm.context import FSMContext

from bot.features.base import FeatureManager
from bot.media_processing import MediaProcessor, ProcessedMedia
from bot.media_processing.models import MediaType
from bot.logging.message_copier import MessageCopier
from bot.logging.interaction_logger import InteractionLogger
from bot.utils.chat_actions import media_processing_chat_action
from bot.services.spam_guard import SPAM_NOTICE

logger = logging.getLogger(__name__)

_VOICE_FAIL_USER_TEXT = (
    "Не расслышал голосовое — фоновый шум или очень тихо.\n"
    "Попробуйте записать ещё раз или напишите текстом."
)


def text_for_feature_route(processed: ProcessedMedia, message: Message) -> str:
    """Текст для маршрута в фичи: приоритет распознанному, иначе text/caption сообщения."""
    if processed.text and str(processed.text).strip():
        return str(processed.text).strip()
    if message.text:
        return message.text.strip()
    if message.caption:
        return message.caption.strip()
    return ""


def is_private_chat(message: Message) -> bool:
    return message.chat.type == ChatType.PRIVATE


def _state_bypasses_private_only(state: Optional[str]) -> bool:
    """FSM, которые обрабатываются не только в личке (поддержка, молитва)."""
    if not state:
        return False
    sl = state.lower()
    return "support" in sl or "prayer" in sl or "scripturechallenge" in sl.replace("_", "")


# =====================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ДЛЯ МАРШРУТИЗАЦИИ
# =====================================================

async def route_message_to_feature(
    message: Message,
    state: FSMContext,
    processed: ProcessedMedia,
    message_id: int,
    feature_manager: FeatureManager
):
    """Маршрутизирует сообщение в соответствующую фичу."""
    user_id = message.from_user.id
    current_state = await state.get_state()
    
    text = text_for_feature_route(processed, message)
    
    logger.info(f"🔄 Routing message for user={user_id}, state={current_state}, text_length={len(text)}")
    
    routed = False
    if current_state:
        current_state_lower = current_state.lower()

        # get_optional, а не get: на другом языке часть фич не поднята, и
        # get бросает KeyError. Без этого падало КАЖДОЕ сообщение — бот
        # показывал меню, но на текст не отвечал.
        if "support" in current_state_lower:
            feature = feature_manager.get_optional("support")
            if feature:
                await feature.handle_message(message, state, text)
                routed = True
        elif "prayer" in current_state_lower:
            feature = feature_manager.get_optional("personal_prayer")
            if feature:
                await feature.handle_message(message, state, text)
                routed = True
        elif "scripturechallenge" in current_state_lower.replace("_", ""):
            feature = feature_manager.get_optional("scripture_challenge")
            if feature:
                await feature.handle_message(message, state, text)
                routed = True

    if not routed:
        challenge_feature = feature_manager.get_optional("scripture_challenge")
        if challenge_feature:
            active = await challenge_feature.user_storage.get_user_active_scripture_challenge(
                user_id
            )
            if active and active.get("status") in ("active", "intake", "planning"):
                await challenge_feature.handle_message(message, state, text)
                return

    if routed:
        return

    if not is_private_chat(message):
        logger.debug(
            "messaging skip: non-private chat_id=%s user=%s",
            message.chat.id,
            user_id,
        )
        return
    feature = feature_manager.get("messaging")
    await feature.handle_chat_message(message, state, text, message_id)


# =====================================================
# ОСНОВНОЙ КЛАСС ОБРАБОТЧИКОВ
# =====================================================

class MessageHandlers:
    """Обработчик всех типов сообщений"""
    
    def __init__(
        self, 
        dp: Dispatcher, 
        feature_manager: FeatureManager,
        media_processor: MediaProcessor,
        message_copier: MessageCopier,
        interaction_logger: InteractionLogger
    ):
        self.dp = dp
        self.features = feature_manager
        self.media_processor = media_processor
        self.message_copier = message_copier
        self.interaction_logger = interaction_logger
        self.bot = None
    
    def set_bot(self, bot):
        """Устанавливает ссылку на бота для доступа к очередям"""
        self.bot = bot
    
    def register_handlers(self):
        """Регистрирует все обработчики.

        Команды (/start, /new_mailing, …) регистрируются в bot_app *до*
        MessageHandlers — иначе universal перехватит их в LLM-очередь.
        """
        self.dp.message.register(self._universal_message_handler)
        self.dp.callback_query.register(
            self._callback_handler,
            ~F.data.startswith("payment_"),
            ~F.data.startswith("pst:"),
            ~F.data.startswith("preset_faq_"),
            ~F.data.startswith("more_button_"),
            ~F.data.startswith("challenge_"),
            ~F.data.startswith("mdraft_"),
            ~F.data.in_({"prayer_start", "molitva_start", "prayer_stress_open"}),
        )
        self.dp.edited_message.register(self._edited_message_handler)
        self.dp.message_reaction.register(self._reaction_handler)
        logger.info("✅ Message handlers registered")
    
    async def _universal_message_handler(
        self,
        message: Message,
        state: FSMContext,
        logged_message_id: Optional[int] = None,
    ):
        """
        Обрабатывает текстовые сообщения и медиа.
        Логирование уже выполнено в middleware (InboundLoggingMiddleware),
        id записи в БД пробрасывается через ``logged_message_id``.
        """
        user_id = message.from_user.id

        current_state = await state.get_state()
        if not is_private_chat(message) and not _state_bypasses_private_only(
            current_state
        ):
            logger.debug(
                "skip universal handler: non-private chat_id=%s type=%s",
                message.chat.id,
                message.chat.type,
            )
            return

        try:
            tg_bot = self.bot.bot if self.bot else None
            if tg_bot:
                async with media_processing_chat_action(tg_bot, message):
                    processed = await self.media_processor.process_message(
                        message, user_id, logged_message_id
                    )
            else:
                processed = await self.media_processor.process_message(
                    message, user_id, logged_message_id
                )
            # Если middleware успел сохранить запись — обновим в ней content
            # после распознавания. Если по какой-то причине не сохранил — тихо
            # пропустим (запись просто останется с исходным текстом из middleware).
            if logged_message_id is not None:
                if processed.text:
                    await self.message_copier.update_message_content(
                        message_id=logged_message_id,
                        content=processed.text,
                        metadata={
                            'confidence': processed.confidence,
                            'media_type': processed.media_type.value,
                            'processing_time_ms': processed.processing_time_ms,
                            **processed.metadata,
                        },
                    )
                elif (
                    processed.media_type == MediaType.VOICE
                    and not processed.has_text
                ):
                    await self.message_copier.update_message_content(
                        message_id=logged_message_id,
                        content="",
                        metadata={
                            'confidence': 0.0,
                            'media_type': processed.media_type.value,
                            'processing_time_ms': processed.processing_time_ms,
                            'error': 'recognition_failed',
                            **processed.metadata,
                        },
                        message_type="voice_failed",
                    )
                else:
                    error_text = f"[{processed.media_type.value} (не удалось обработать)]"
                    await self.message_copier.update_message_content(
                        message_id=logged_message_id,
                        content=error_text,
                        metadata={
                            'confidence': 0.0,
                            'media_type': processed.media_type.value,
                            'processing_time_ms': processed.processing_time_ms,
                            'error': 'recognition_failed',
                            **processed.metadata,
                        },
                    )

            # A failed download/size check is not a question for the model.
            if processed.metadata.get('error') in {'file_too_large', 'download_failed'}:
                await message.answer(
                    'Не удалось загрузить файл. Попробуйте прислать файл меньшего размера '
                    'или напишите ваш вопрос текстом.'
                )
                return

            # Голос без текста — один ответ пользователю, в LLM не отправляем
            if (
                processed.media_type == MediaType.VOICE
                and not processed.has_text
                and is_private_chat(message)
            ):
                try:
                    await message.answer(_VOICE_FAIL_USER_TEXT)
                except Exception as e:
                    logger.warning("voice_failed notice uid=%s: %s", user_id, e)
                return
            
            # Добавляем в очередь на обработку
            if self.bot:
                accepted = await self.bot.add_to_queue(user_id, {
                    'message': message,
                    'processed': processed,
                    'message_id': None  # message_id больше не нужен здесь
                })
                if not accepted and self.bot.spam_guard.should_notify(user_id):
                    await message.answer(SPAM_NOTICE)
            else:
                # Аварийный случай
                await route_message_to_feature(
                    message, state, processed, None, self.features
                )
            
        except Exception as e:
            logger.error(f"❌ Error in universal message handler: {e}", exc_info=True)
    
    async def _callback_handler(self, callback: CallbackQuery, state: FSMContext):
        """
        Обрабатывает callback'и, не пойманные узкими хендлерами (платежи, FAQ и т.д.).
        Регистрируйте специфичные callback'и отдельными фичами *до* MessageHandlers.
        """
        logger.warning("⚠️ Unhandled callback: %s", callback.data)
        await callback.answer("❌ Действие недоступно", show_alert=True)
    
    async def _edited_message_handler(self, message: Message, state: FSMContext):
        """
        Обрабатывает отредактированные сообщения.
        Логирование уже выполнено в middleware.
        """
        logger.debug(f"✏️ Edited message from user {message.from_user.id}")
    
    async def _reaction_handler(self, message_reaction, state: FSMContext):
        """
        Обрабатывает реакции.
        Логирование уже выполнено в middleware.
        """
        logger.debug(f"👍 Reaction from user {message_reaction.user.id}")
