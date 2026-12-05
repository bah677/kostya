# bot/features/support.py
import asyncio
import html
import logging
import re
from datetime import datetime
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatType, ParseMode
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    User,
)

from bot.admin_guard import is_telegram_admin
from bot.features.base import BaseFeature
from bot.texts import ru_support as support_txt
from bot.utils.admin_channel import (
    admin_channel_chat_id,
    edit_admin_channel_message,
    send_admin_animation_bytes,
    send_admin_document_bytes,
    send_admin_html_message,
    send_admin_html_message_main_bot,
    send_admin_photo_bytes,
    send_admin_video_bytes,
    send_admin_video_note_bytes,
    send_admin_voice_bytes,
)
from bot.filters import PRIVATE_CHAT_ONLY
from bot.states import SupportStates
from bot.utils.user_ui import render_user_screen
from config import config

logger = logging.getLogger(__name__)

_TICKET_MEDIA_CAPTION_MAX = 900
_TICKET_PATTERN = re.compile(r"#?(TKT_CL)[A-Z0-9]+", re.IGNORECASE)
_CB_DRAFT_PREFIX = "stkd:"


class SupportFeature(BaseFeature):
    """Поддержка, обратная связь и доставка ответов админки пользователям."""

    @property
    def name(self) -> str:
        return "support"

    def __init__(self, user_storage):
        super().__init__()
        self.user_storage = user_storage
        self._current_mode: Dict[int, str] = {}
        self._bot: Optional[Bot] = None
        self.check_interval = 60
        self._monitor_running = False
        self._monitor_task: Optional[asyncio.Task] = None

    def set_bot(self, telegram_app):
        """Основной бот нужен для скачивания вложений и ответов пользователям."""
        self._bot = telegram_app.bot if telegram_app else None

    async def initialize(self) -> None:
        await super().initialize()
        self._monitor_running = True
        self._monitor_task = asyncio.create_task(self._answered_tickets_loop())
        logger.info(
            f"[{self.name}] Мониторинг ответов поддержки запущен (interval={self.check_interval}s)"
        )

    async def teardown(self) -> None:
        """Останавливает фоновый цикл мониторинга тикетов."""
        self._monitor_running = False
        if self._monitor_task:
            self._monitor_task.cancel()
            try:
                await self._monitor_task
            except asyncio.CancelledError:
                pass
            self._monitor_task = None
        logger.info(f"[{self.name}] Мониторинг ответов поддержки остановлен")

    def register_handlers(self, dp: Dispatcher) -> None:
        dp.message.register(self.start_feedback, PRIVATE_CHAT_ONLY, Command("feedback"))

        gid = admin_channel_chat_id()
        if gid and config.SUPPORT_THREAD_ID > 0:
            dp.message.register(
                self._support_thread_reply,
                F.chat.id == gid,
                F.message_thread_id == config.SUPPORT_THREAD_ID,
                F.reply_to_message,
                F.text,
            )
            dp.callback_query.register(
                self._support_draft_callback,
                F.data.startswith(_CB_DRAFT_PREFIX),
            )
            logger.info(
                "[%s] Reply на тикеты + AI-черновики: chat=%s thread=%s",
                self.name,
                gid,
                config.SUPPORT_THREAD_ID,
            )

    async def start_support(
        self, message: Message, state: FSMContext, *, edit: bool = False
    ) -> None:
        user_id = message.from_user.id
        self._current_mode[user_id] = "support"
        await state.set_state(SupportStates.waiting_for_message)

        await render_user_screen(
            message,
            text=support_txt.SUPPORT_START_HTML,
            edit=edit,
        )

        logger.info(f"✅ Support started for user_id={user_id}")

    async def start_feedback(
        self, message: Message, state: FSMContext, *, edit: bool = False
    ) -> None:
        user_id = message.from_user.id
        self._current_mode[user_id] = "feedback"
        await state.set_state(SupportStates.waiting_for_message)

        await render_user_screen(
            message,
            text=support_txt.FEEDBACK_START_HTML,
            edit=edit,
        )

        logger.info(f"✅ Feedback started for user_id={user_id}")

    async def handle_message(self, message: Message, state: FSMContext, text: str) -> None:
        user_id = message.from_user.id
        content = text.strip()
        mode = self._current_mode.get(user_id, "support")

        try:
            if not content:
                await message.answer(support_txt.MSG_EMPTY)
                return

            if mode == "feedback":
                topic = support_txt.TOPIC_FEEDBACK
            else:
                topic = support_txt.TOPIC_SUPPORT

            ticket_number = await self.user_storage.create_support_ticket(
                user_id=user_id,
                topic=topic,
                message=content,
            )

            if not ticket_number:
                logger.error(f"❌ Failed to create ticket for user_id={user_id}")
                await message.answer(support_txt.MSG_CREATE_FAILED)
                await state.clear()
                self._current_mode.pop(user_id, None)
                return

            created_time = datetime.now().strftime("%d.%m.%Y %H:%M")

            if mode == "feedback":
                success_message = support_txt.MSG_FEEDBACK_THANKS
            else:
                success_message = support_txt.ticket_created_html(
                    ticket_number=ticket_number,
                    created_time=created_time,
                    content=content,
                )

            await message.answer(success_message, parse_mode=ParseMode.HTML)

            await self._notify_admins_about_ticket(
                ticket_number=ticket_number,
                user_id=user_id,
                message_text=content,
                user=message.from_user,
                is_feedback=(mode == "feedback"),
            )
            await self._forward_ticket_media_to_admin(
                message=message,
                ticket_number=ticket_number,
                user_id=user_id,
                user=message.from_user,
                is_feedback=(mode == "feedback"),
            )

            if mode != "feedback" and getattr(config, "SUPPORT_AI_DRAFT_ENABLED", True):
                self._enqueue_ai_draft(ticket_number)

            await state.clear()
            self._current_mode.pop(user_id, None)

            logger.info(f"✅ Ticket {ticket_number} created for user_id={user_id} (mode={mode})")

        except Exception as e:
            logger.error(f"❌ Failed to create ticket for user_id={user_id}: {e}", exc_info=True)
            await message.answer(support_txt.MSG_ERROR_GENERIC)
            await state.clear()
            self._current_mode.pop(user_id, None)

    async def send_admin_ticket_notification(
        self,
        *,
        ticket_number: str,
        user_id: int,
        message_text: str,
        user,
        is_feedback: bool = True,
    ) -> None:
        """Уведомление админ-канала о тикете (из support, mailing-кнопок, напоминаний подписки и т. п.)."""
        if not self._bot:
            logger.warning("send_admin_ticket_notification: bot не задан")
            return
        await self._notify_admins_about_ticket(
            ticket_number=ticket_number,
            user_id=user_id,
            message_text=message_text,
            user=user,
            is_feedback=is_feedback,
        )

    async def _notify_admins_about_ticket(
        self,
        ticket_number: str,
        user_id: int,
        message_text: str,
        user,
        is_feedback: bool = False,
    ) -> None:
        if not config.ADMIN_CHANNEL_ID:
            logger.warning("⚠️ Admin channel not configured, skipping notification")
            return

        user_name = user.first_name or ""
        if user.last_name:
            user_name += f" {user.last_name}"
        username_str = f"@{user.username}" if user.username else support_txt.NO_USERNAME

        if is_feedback:
            title = support_txt.ADMIN_TITLE_FEEDBACK
        else:
            title = support_txt.ADMIN_TITLE_SUPPORT

        esc_msg = html.escape(message_text[:500]) + ("..." if len(message_text) > 500 else "")
        notification_text = support_txt.admin_ticket_notification_html(
            title=title,
            ticket_number=ticket_number,
            user_name=user_name,
            username_str=username_str,
            user_id=user_id,
            esc_msg=esc_msg,
            created_time=datetime.now().strftime("%d.%m.%Y %H:%M"),
        )
        if not is_feedback:
            notification_text += "\n\n<i>Reply на это сообщение — свой ответ.</i>"
            if config.SUPPORT_AI_DRAFT_ENABLED:
                notification_text += "\n<i>Через минуту придёт 🤖 черновик ИИ.</i>"

        try:
            thread_kw = (
                config.SUPPORT_THREAD_ID
                if config.SUPPORT_THREAD_ID and config.SUPPORT_THREAD_ID > 0
                else None
            )
            msg_id = await send_admin_html_message_main_bot(
                self._bot,
                notification_text,
                thread_id=thread_kw,
            )
            if msg_id:
                await self.user_storage.update_support_ticket_channel(
                    ticket_number,
                    channel_message_id=int(msg_id),
                    channel_thread_id=thread_kw,
                )
                logger.info(
                    f"✅ Admin notification sent for ticket {ticket_number} (feedback={is_feedback})"
                )
            else:
                logger.error(f"❌ Failed to send admin notification for ticket {ticket_number}")
        except Exception as e:
            logger.error(f"❌ Error notifying admins about ticket {ticket_number}: {e}", exc_info=True)

    def _pick_ticket_media(self, message: Message) -> Optional[Tuple[str, str, str, str]]:
        """
        Telegram method name (sendPhoto …), multipart field name, file_id, filename for upload.
        """
        if message.photo:
            p = message.photo[-1]
            return ("sendPhoto", "photo", p.file_id, "photo.jpg")
        if message.video:
            v = message.video
            fn = v.file_name or "video.mp4"
            return ("sendVideo", "video", v.file_id, fn)
        if message.animation:
            a = message.animation
            fn = a.file_name or "animation.mp4"
            return ("sendAnimation", "animation", a.file_id, fn)
        if message.document:
            d = message.document
            fn = d.file_name or "document.bin"
            return ("sendDocument", "document", d.file_id, fn)
        if message.audio:
            a = message.audio
            fn = a.file_name or "audio.mp3"
            return ("sendAudio", "audio", a.file_id, fn)
        if message.voice:
            v = message.voice
            return ("sendVoice", "voice", v.file_id, "voice.ogg")
        if message.video_note:
            vn = message.video_note
            return ("sendVideoNote", "video_note", vn.file_id, "video_note.mp4")
        if message.sticker:
            st = message.sticker
            if st.is_video:
                ext = "webm"
            elif st.is_animated:
                ext = "tgs"
            else:
                ext = "webp"
            return ("sendDocument", "document", st.file_id, f"sticker.{ext}")
        return None

    def _ticket_media_caption_html(
        self,
        ticket_number: str,
        user_id: int,
        user,
        is_feedback: bool,
    ) -> str:
        username_str = f"@{user.username}" if user.username else support_txt.NO_USERNAME
        title = (
            support_txt.MEDIA_TITLE_FEEDBACK
            if is_feedback
            else support_txt.MEDIA_TITLE_SUPPORT
        )
        caption = support_txt.ticket_media_caption_html(
            title=title,
            ticket_number=ticket_number,
            user_full_name=user.full_name,
            username_str=username_str,
            user_id=user_id,
        )
        if len(caption) > _TICKET_MEDIA_CAPTION_MAX:
            caption = caption[: _TICKET_MEDIA_CAPTION_MAX - 3] + "..."
        return caption

    async def _forward_ticket_media_to_admin(
        self,
        message: Message,
        ticket_number: str,
        user_id: int,
        user,
        is_feedback: bool,
    ) -> None:
        if not config.ADMIN_CHANNEL_ID:
            return
        if not self._bot:
            logger.warning("⚠️ Bot not configured on SupportFeature, skip media relay")
            return

        picked = self._pick_ticket_media(message)
        if not picked:
            return

        _api_method, media_type, file_id, filename = picked
        try:
            tg_file = await self._bot.get_file(file_id)
            buf = BytesIO()
            await self._bot.download_file(tg_file.file_path, buf)
            blob = buf.getvalue()
            if not blob:
                logger.warning(f"⚠️ Empty media download for ticket {ticket_number}")
                return

            caption = self._ticket_media_caption_html(ticket_number, user_id, user, is_feedback)
            thread_kw = (
                config.SUPPORT_THREAD_ID
                if config.SUPPORT_THREAD_ID and config.SUPPORT_THREAD_ID > 0
                else None
            )
            if media_type == "photo":
                ok = await send_admin_photo_bytes(
                    self._bot,
                    data=blob,
                    filename=filename or "photo.jpg",
                    caption=caption,
                    thread_id=thread_kw,
                )
            elif media_type == "video":
                ok = await send_admin_video_bytes(
                    self._bot,
                    data=blob,
                    filename=filename or "video.mp4",
                    caption=caption,
                    thread_id=thread_kw,
                )
            elif media_type == "animation":
                ok = await send_admin_animation_bytes(
                    self._bot,
                    data=blob,
                    filename=filename or "animation.mp4",
                    caption=caption,
                    thread_id=thread_kw,
                )
            elif media_type == "voice":
                ok = await send_admin_voice_bytes(
                    self._bot,
                    data=blob,
                    filename=filename or "voice.ogg",
                    caption=caption,
                    thread_id=thread_kw,
                )
            elif media_type == "audio":
                ok = await send_admin_document_bytes(
                    self._bot,
                    data=blob,
                    filename=filename or "audio.mp3",
                    caption=caption,
                    thread_id=thread_kw,
                )
            elif media_type == "video_note":
                vn_ok = await send_admin_video_note_bytes(
                    self._bot,
                    data=blob,
                    filename=filename or "video_note.mp4",
                    thread_id=thread_kw,
                )
                cap_ok = await send_admin_html_message(
                    self._bot, caption, thread_id=thread_kw
                )
                ok = vn_ok and cap_ok
            else:
                ok = await send_admin_document_bytes(
                    self._bot,
                    data=blob,
                    filename=filename or "document.bin",
                    caption=caption,
                    thread_id=thread_kw,
                )
            if ok:
                logger.info(f"✅ Admin media forwarded for ticket {ticket_number}")
            else:
                logger.error(f"❌ Failed to forward ticket media for ticket {ticket_number}")
        except Exception as e:
            logger.error(
                f"❌ Error forwarding ticket media ({ticket_number}): {e}",
                exc_info=True,
            )

    # ------------------------------------------------------------------ #
    # AI-черновик ответа + reply админа в топике поддержки
    # ------------------------------------------------------------------ #

    def _draft_keyboard(self, ticket_number: str) -> InlineKeyboardMarkup:
        tn = ticket_number.strip().upper()
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✅ Отправить черновик",
                        callback_data=f"{_CB_DRAFT_PREFIX}ok:{tn}",
                    ),
                    InlineKeyboardButton(
                        text="🔄 Заново",
                        callback_data=f"{_CB_DRAFT_PREFIX}rg:{tn}",
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text="🔒 Закрыть без ответа",
                        callback_data=f"{_CB_DRAFT_PREFIX}cl:{tn}",
                    ),
                ],
            ]
        )

    def _format_draft_admin_message(self, ticket_number: str, draft: str) -> str:
        esc_draft = html.escape(draft.strip())
        return (
            f"🤖 <b>Черновик ответа</b> · <code>{html.escape(ticket_number)}</code>\n\n"
            f"{esc_draft}\n\n"
            f"━━━━━━━━━━━━━━━━━━━━━\n"
            f"· <b>✅ Отправить</b> — как есть\n"
            f"· <b>Reply сюда: /fix что поправить</b> — переписать черновик\n"
            f"· <b>Reply сюда своим текстом</b> — отправить его вместо черновика\n"
            f"· <b>🔒 Закрыть без ответа</b> — если уже разобрались в личке"
        )

    async def _revise_draft(
        self,
        *,
        ticket_number: str,
        instruction: str,
        admin: User,
    ) -> bool:
        """Переписывает черновик по замечанию админа и обновляет сообщение."""
        row = await self.user_storage.get_ticket_by_number(ticket_number)
        if not row:
            return False
        before = (row.get("ai_draft_response") or "").strip()
        if not before:
            return False

        from bot.services.support_ai_draft import revise_support_ticket_draft

        revised = await revise_support_ticket_draft(
            self.user_storage,
            user_id=int(row["user_id"]),
            ticket_number=ticket_number,
            user_message=str(row.get("user_message") or ""),
            current_draft=before,
            instruction=instruction,
        )
        if not revised:
            return False

        # Замечание пишем в любом случае: оно ценно и само по себе —
        # повторяющиеся правки уходят в промпт будущих черновиков.
        rnd = await self.user_storage.add_support_draft_revision(
            ticket_number=ticket_number,
            instruction=instruction,
            draft_before=before,
            draft_after=revised,
            admin_id=admin.id,
        )

        mid = row.get("ai_draft_message_id")
        text = self._format_draft_admin_message(ticket_number, revised)
        if rnd:
            text += f"\n· правка №{rnd}: {html.escape(instruction[:200])}"
        edited = False
        if mid:
            edited = await edit_admin_channel_message(
                self._bot,
                message_id=int(mid),
                text=text,
                reply_markup=self._draft_keyboard(ticket_number),
            )
        await self.user_storage.save_support_ai_draft(
            ticket_number,
            draft_text=revised,
            draft_message_id=int(mid) if mid else None,
        )
        logger.info(
            "support draft revised ticket=%s round=%s edited=%s",
            ticket_number,
            rnd,
            edited,
        )
        return True

    async def _close_ticket_silently(
        self, *, ticket_number: str, admin: User, note: str = ""
    ) -> bool:
        """Закрыть тикет, ничего не отправляя пользователю.

        Нужно, когда админ уже разобрался с человеком в личке: штатный путь
        закрытия идёт только через отправку ответа, и без этого тикеты
        оставались висеть открытыми.
        """
        row = await self.user_storage.update_ticket_status_only(
            ticket_number, "closed", admin_id=admin.id
        )
        if not row:
            return False
        logger.info(
            "support ticket closed silently ticket=%s admin=%s note=%r",
            ticket_number,
            admin.id,
            note[:120],
        )
        return True

    def _enqueue_ai_draft(self, ticket_number: str) -> None:
        asyncio.create_task(
            self._generate_and_post_ai_draft(ticket_number),
            name=f"support_draft_{ticket_number[-8:]}",
        )

    async def _generate_and_post_ai_draft(self, ticket_number: str) -> None:
        if not self._bot:
            return
        ticket_number = ticket_number.strip().upper()
        row = await self.user_storage.get_ticket_by_number(ticket_number)
        if not row or row.get("status") not in ("open", "delivery_failed"):
            return
        from bot.services.support_ai_draft import generate_support_ticket_draft

        draft = await generate_support_ticket_draft(
            self.user_storage,
            user_id=int(row["user_id"]),
            ticket_number=ticket_number,
            topic=str(row.get("topic") or ""),
            user_message=str(row.get("user_message") or ""),
            ticket_created_at=row.get("created_at"),
        )
        thread_id = (
            int(row["channel_thread_id"])
            if row.get("channel_thread_id")
            else (
                config.SUPPORT_THREAD_ID
                if config.SUPPORT_THREAD_ID and config.SUPPORT_THREAD_ID > 0
                else None
            )
        )
        if not draft:
            await send_admin_html_message(
                self._bot,
                f"⚠️ <b>Черновик не собрался</b> · <code>{html.escape(ticket_number)}</code>\n"
                f"Ответьте на тикет вручную (reply выше).",
                thread_id=thread_id,
            )
            return

        text = self._format_draft_admin_message(ticket_number, draft)
        msg_id = await send_admin_html_message_main_bot(
            self._bot,
            text,
            thread_id=thread_id,
            reply_markup=self._draft_keyboard(ticket_number),
        )
        if not msg_id:
            logger.error("support draft post failed ticket=%s", ticket_number)
            return
        await self.user_storage.save_support_ai_draft(
            ticket_number,
            draft_text=draft,
            draft_message_id=int(msg_id),
        )
        logger.info("support AI draft posted ticket=%s mid=%s", ticket_number, msg_id)

    def _extract_ticket_number(self, text: str) -> Optional[str]:
        if not text:
            return None
        m = _TICKET_PATTERN.search(text)
        if not m:
            return None
        return m.group(0).lstrip("#").upper()

    async def _resolve_ticket_from_reply(
        self, orig: Message
    ) -> tuple[Optional[str], bool]:
        if not orig:
            return None, False
        draft_row = await self.user_storage.get_open_ticket_by_draft_message_id(
            int(orig.message_id)
        )
        if draft_row:
            return str(draft_row["ticket_number"]), True
        orig_text = orig.text or orig.caption or ""
        ticket_number = self._extract_ticket_number(orig_text)
        return ticket_number, False

    async def _support_ticket_reply_error(self, ticket_number: str) -> str:
        ticket_number = (ticket_number or "").strip().upper()
        row = await self.user_storage.get_ticket_by_number(ticket_number)
        if not row:
            return f"Тикет {ticket_number} не найден в базе."
        status = str(row.get("status") or "")
        return (
            f"Тикет {ticket_number} в статусе «{status}» — "
            "ответ сейчас принять нельзя."
        )

    async def _deliver_ticket_reply(
        self,
        *,
        ticket_number: str,
        body: str,
        admin: User,
        orig_for_append: Optional[Message] = None,
        from_ai_draft: bool = False,
    ) -> tuple[bool, Optional[str]]:
        row = await self.user_storage.apply_support_ticket_admin_reply(
            ticket_number,
            body,
            admin.id,
        )
        if not row:
            return False, await self._support_ticket_reply_error(ticket_number)

        # Отправленный ответ — одобренный: кладём пару «обращение → ответ» в
        # базу, чтобы следующий черновик по похожему вопросу опирался на него,
        # а не сочинял заново. Источник различаем: отправленный как есть
        # черновик подтверждает модель, свой текст админа — поправляет её.
        try:
            ticket_row = await self.user_storage.get_ticket_by_number(ticket_number)
            question = str((ticket_row or {}).get("user_message") or "").strip()
            if question:
                await self.user_storage.add_support_faq_entry(
                    question=question,
                    answer=body,
                    ticket_number=ticket_number,
                    approved_by=admin.id,
                    source="draft_sent" if from_ai_draft else "admin_reply",
                )
        except Exception as e:
            logger.debug("support faq store ticket=%s: %s", ticket_number, e)

        user_dm = self._format_response_message(
            {"ticket_number": ticket_number, "admin_response": body}
        )
        ok_send = False
        try:
            await self._bot.send_message(
                int(row["user_id"]),
                user_dm,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            ok_send = True
        except Exception as send_exc:
            logger.warning(
                "support reply send failed ticket=%s user=%s: %s",
                ticket_number,
                row.get("user_id"),
                send_exc,
            )

        await self.user_storage.update_ticket_status(
            ticket_number,
            "closed" if ok_send else "answered",
            admin_id=admin.id,
            admin_response=body,
        )

        append_mid: Optional[int] = None
        append_chat_id: Optional[int] = None
        append_orig_text = ""
        if orig_for_append and orig_for_append.chat and not from_ai_draft:
            append_mid = int(orig_for_append.message_id)
            append_chat_id = int(orig_for_append.chat.id)
            append_orig_text = orig_for_append.text or orig_for_append.caption or ""
        ticket_for_append = await self.user_storage.get_ticket_by_number(ticket_number)
        if from_ai_draft and ticket_for_append:
            ch_mid = int(ticket_for_append.get("channel_message_id") or 0)
            gid = admin_channel_chat_id()
            if ch_mid and gid:
                append_mid = ch_mid
                append_chat_id = gid if isinstance(gid, int) else None
                if append_chat_id is None and isinstance(gid, str) and gid.lstrip("-").isdigit():
                    append_chat_id = int(gid)
                append_orig_text = self._ticket_channel_stub_text(ticket_for_append)
        if append_mid and append_chat_id:
            await self._append_support_answer_block_by_id(
                chat_id=append_chat_id,
                message_id=append_mid,
                reply_text=body,
                admin=admin,
                original_text=append_orig_text,
            )

        ticket = ticket_for_append or await self.user_storage.get_ticket_by_number(
            ticket_number
        )
        draft_mid = int(ticket.get("ai_draft_message_id") or 0) if ticket else 0
        if draft_mid and self._bot:
            suffix = (
                "\n\n━━━━━━━━━━━━━━━━━━━━━\n"
                f"✅ <b>Отправлено</b> ({'черновик ИИ' if from_ai_draft else 'ответ админа'})"
            )
            await edit_admin_channel_message(
                self._bot,
                message_id=draft_mid,
                text=self._format_draft_admin_message(
                    ticket_number, ticket.get("ai_draft_response") or body
                )
                + suffix,
                chat_id=admin_channel_chat_id(),
                reply_markup=None,
            )
            await self.user_storage.clear_support_ai_draft_message(ticket_number)

        return ok_send, None

    def _ticket_channel_stub_text(self, ticket: Dict[str, Any]) -> str:
        tn = html.escape(str(ticket.get("ticket_number") or ""))
        msg = html.escape(str(ticket.get("user_message") or "")[:300])
        return (
            f"🆕 <b>НОВЫЙ ТИКЕТ ПОДДЕРЖКИ</b>\n\n"
            f"🎫 <b>Номер:</b> <code>{tn}</code>\n"
            f"💬 <b>Сообщение:</b>\n{msg}"
        )

    async def _append_support_answer_block_by_id(
        self,
        *,
        chat_id: int,
        message_id: int,
        reply_text: str,
        admin: User,
        original_text: str = "",
    ) -> None:
        base = re.sub(r"#\w+", "", original_text or "").strip()
        while "\n\n\n" in base:
            base = base.replace("\n\n\n", "\n\n")
        ts = datetime.now().strftime("%d.%m.%Y %H:%M")
        un = f" (@{admin.username})" if admin.username else ""
        block = (
            f"\n\n━━━━━━━━━━━━━━━━━━━━━\n"
            f"✅ <b>Ответ поддержки</b>\n"
            f"👤 <b>Админ:</b> {html.escape(admin.full_name)}{html.escape(un)}\n"
            f"⏰ <b>Время:</b> {ts}\n\n"
            f"{html.escape(reply_text)}"
        )
        new_text = (base + block) if base else block.lstrip()
        await edit_admin_channel_message(
            self._bot,
            message_id=message_id,
            text=new_text,
            chat_id=chat_id,
        )

    async def _ensure_support_admin(self, message: Message) -> bool:
        if message.chat.type != ChatType.SUPERGROUP:
            return False
        if message.from_user is None or message.from_user.is_bot:
            return False
        uid = message.from_user.id
        if not await is_telegram_admin(self.user_storage, uid):
            await message.reply(
                "⛔ Нет доступа. Telegram ID должен быть в таблице <code>admins</code>.",
                parse_mode=ParseMode.HTML,
            )
            return False
        return True

    async def _support_thread_reply(self, message: Message) -> None:
        if not self._bot:
            return
        if not await self._ensure_support_admin(message):
            return

        processing = await message.reply("⏳ Записываю ответ в тикет…")
        ticket_number: Optional[str] = None
        err: Optional[str] = None

        try:
            orig = message.reply_to_message
            ticket_number, is_draft = await self._resolve_ticket_from_reply(orig)
            if not ticket_number:
                err = "Не найден номер тикета (ожидается TKT_CL…) в сообщении."
                return

            body = (message.text or "").strip()
            if not body:
                err = "Пустой ответ."
                return

            # Reply на черновик с командой — не ответ человеку, а работа с
            # черновиком: /fix правит его, /close закрывает тикет молча.
            low = body.casefold()
            if low.startswith(("/fix", "/правка")):
                if not config.SUPPORT_AI_DRAFT_ENABLED:
                    err = "ИИ-черновики отключены."
                    return
                instruction = body.split(maxsplit=1)
                instruction = instruction[1].strip() if len(instruction) > 1 else ""
                if not instruction:
                    err = "После /fix напишите, что именно поправить."
                    return
                await processing.edit_text("⏳ Правлю черновик…")
                ok = await self._revise_draft(
                    ticket_number=ticket_number,
                    instruction=instruction,
                    admin=message.from_user,
                )
                err = None if ok else "Не удалось переписать черновик."
                if ok:
                    await processing.delete()
                return
            if low.startswith(("/close", "/закрыть")):
                note = body.split(maxsplit=1)
                note = note[1].strip() if len(note) > 1 else ""
                ok = await self._close_ticket_silently(
                    ticket_number=ticket_number,
                    admin=message.from_user,
                    note=note,
                )
                err = None if ok else "Не удалось закрыть тикет."
                if ok:
                    await processing.edit_text(
                        f"🔒 Тикет {ticket_number} закрыт без ответа. "
                        "Пользователю ничего не отправлено."
                    )
                return

            ok_send, err = await self._deliver_ticket_reply(
                ticket_number=ticket_number,
                body=body,
                admin=message.from_user,
                orig_for_append=orig if not is_draft else orig,
                from_ai_draft=is_draft,
            )
            if err:
                return

            if ok_send:
                await self._dm_ok(
                    message.from_user.id,
                    "✅ Ответ по тикету отправлен пользователю; тикет закрыт.",
                )
            else:
                await self._dm_ok(
                    message.from_user.id,
                    "⚠️ Ответ записан, но отправка пользователю не удалась — "
                    "доставит фоновый цикл поддержки.",
                )
        except Exception as e:
            logger.exception("support_thread_reply: %s", e)
            err = str(e)[:200]
        finally:
            for mid in (processing.message_id, message.message_id):
                try:
                    await self._bot.delete_message(message.chat.id, mid)
                except Exception:
                    pass
            if err:
                await self._dm_err(message.from_user.id, err, ticket_number)

    async def _support_draft_callback(self, query: CallbackQuery) -> None:
        if not self._bot or query.from_user is None:
            return
        if not await is_telegram_admin(self.user_storage, query.from_user.id):
            await query.answer("Нет доступа", show_alert=True)
            return

        raw = (query.data or "").removeprefix(_CB_DRAFT_PREFIX)
        if ":" not in raw:
            await query.answer("Неверная кнопка", show_alert=True)
            return
        action, ticket_number = raw.split(":", 1)
        ticket_number = ticket_number.strip().upper()
        action = action.strip().lower()

        if action == "rg":
            if not config.SUPPORT_AI_DRAFT_ENABLED:
                await query.answer("ИИ-черновики отключены.", show_alert=True)
                return
            await query.answer("Перегенерирую…")
            if query.message:
                await edit_admin_channel_message(
                    self._bot,
                    message_id=query.message.message_id,
                    text=(
                        f"⏳ <b>Перегенерация</b> · <code>{html.escape(ticket_number)}</code>"
                    ),
                    chat_id=query.message.chat.id,
                    reply_markup=None,
                )
            await self._generate_and_post_ai_draft(ticket_number)
            return

        if action == "cl":
            closed = await self._close_ticket_silently(
                ticket_number=ticket_number, admin=query.from_user
            )
            if not closed:
                await query.answer("Не удалось закрыть", show_alert=True)
                return
            await query.answer("Закрыт без ответа")
            if query.message:
                await edit_admin_channel_message(
                    self._bot,
                    message_id=query.message.message_id,
                    text=(
                        f"🔒 <b>Тикет закрыт без ответа</b> · "
                        f"<code>{html.escape(ticket_number)}</code>\n\n"
                        "Пользователю ничего не отправлено."
                    ),
                    chat_id=query.message.chat.id,
                    reply_markup=None,
                )
            return

        if action != "ok":
            await query.answer("Неизвестная кнопка", show_alert=True)
            return

        ticket = await self.user_storage.get_ticket_by_number(ticket_number)
        if not ticket:
            await query.answer("Тикет не найден", show_alert=True)
            return
        if ticket.get("status") not in ("open", "delivery_failed"):
            await query.answer("Тикет уже закрыт", show_alert=True)
            return
        body = (ticket.get("ai_draft_response") or "").strip()
        if not body:
            await query.answer("Черновик пуст — нажмите «Заново»", show_alert=True)
            return

        await query.answer("Отправляю…")
        ok_send, err = await self._deliver_ticket_reply(
            ticket_number=ticket_number,
            body=body,
            admin=query.from_user,
            orig_for_append=query.message,
            from_ai_draft=True,
        )
        if err:
            await self._dm_err(query.from_user.id, err, ticket_number)
            return
        if ok_send:
            await self._dm_ok(
                query.from_user.id,
                f"✅ Черновик по {ticket_number} отправлен пользователю.",
            )
        else:
            await self._dm_ok(
                query.from_user.id,
                f"⚠️ Ответ записан; доставит фоновый цикл ({ticket_number}).",
            )

    async def _dm_ok(self, admin_id: int, text: str) -> None:
        try:
            await self._bot.send_message(admin_id, text, parse_mode=ParseMode.HTML)
        except Exception as e:
            logger.debug("dm_ok to admin %s: %s", admin_id, e)

    async def _dm_err(
        self, admin_id: int, err: str, label: Optional[str] = None
    ) -> None:
        prefix = f"❌ {label}: " if label else "❌ "
        try:
            await self._bot.send_message(
                admin_id, f"{prefix}{html.escape(err)}", parse_mode=ParseMode.HTML
            )
        except Exception as e:
            logger.debug("dm_err to admin %s: %s", admin_id, e)

    async def _answered_tickets_loop(self) -> None:
        while self._monitor_running:
            try:
                await self._check_answered_tickets_once()
                await asyncio.sleep(self.check_interval)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"❌ Error in support answered-tickets loop: {e}")
                await asyncio.sleep(self.check_interval)

    async def _check_answered_tickets_once(self) -> int:
        try:
            tickets = await self._get_answered_tickets()
            if not tickets:
                return 0

            logger.info(f"📬 Found {len(tickets)} answered tickets to process")
            processed_count = 0
            for ticket in tickets:
                try:
                    if await self._process_answered_ticket(ticket):
                        processed_count += 1
                except Exception as e:
                    logger.error(f"❌ Error processing ticket {ticket['ticket_number']}: {e}")
                    await self._update_ticket_status(ticket_id=ticket["id"], new_status="delivery_failed")

            if processed_count > 0:
                logger.info(f"✅ Successfully processed {processed_count} tickets")
            return processed_count
        except Exception as e:
            logger.error(f"❌ Critical error in support ticket monitor: {e}", exc_info=True)
            return 0

    async def _process_answered_ticket(self, ticket: Dict[str, Any]) -> bool:
        message_text = self._format_response_message(ticket)
        sent = await self._send_support_reply_to_user(
            user_id=ticket["user_id"],
            text=message_text,
        )
        if sent:
            await self._update_ticket_status(ticket_id=ticket["id"], new_status="closed")
            logger.info(
                f"✅ Ticket {ticket['ticket_number']} closed, response sent to user {ticket['user_id']}"
            )
            return True

        await self._update_ticket_status(ticket_id=ticket["id"], new_status="delivery_failed")
        logger.warning(
            f"⚠️ Ticket {ticket['ticket_number']} marked as delivery_failed for user {ticket['user_id']}"
        )
        return False

    def _format_response_message(self, ticket: Dict[str, Any]) -> str:
        return support_txt.support_ticket_reply_html(
            ticket_number=str(ticket["ticket_number"]),
            admin_response=str(ticket.get("admin_response") or ""),
        )

    async def _send_support_reply_to_user(self, user_id: int, text: str) -> bool:
        if not self._bot:
            logger.error("❌ Cannot send support reply: bot not set")
            return False
        try:
            await self._bot.send_message(
                chat_id=user_id,
                text=text,
                parse_mode=ParseMode.HTML,
            )
            return True
        except Exception as e:
            error_str = str(e).lower()
            if any(err in error_str for err in ("blocked", "deactivated", "chat not found")):
                logger.warning(f"👤 User {user_id} has blocked the bot or deleted account")
            else:
                logger.error(f"❌ Failed to send support message to user {user_id}: {e}")
            return False

    async def _get_answered_tickets(self) -> List[Dict[str, Any]]:
        try:
            async with self.user_storage.get_connection() as conn:
                rows = await conn.fetch(
                    """
                    SELECT 
                        ticket_id AS id,
                        ticket_number,
                        user_id,
                        admin_response,
                        topic,
                        user_message,
                        created_at,
                        updated_at
                    FROM support_tickets 
                    WHERE status = 'answered' 
                      AND admin_response IS NOT NULL
                      AND admin_response != ''
                    ORDER BY updated_at ASC
                    """
                )
                return [dict(row) for row in rows]
        except Exception as e:
            from storage.log_util import log_storage_failure

            log_storage_failure(logger, "❌ Failed to get answered tickets", e)
            return []

    async def _update_ticket_status(self, ticket_id: int, new_status: str) -> bool:
        try:
            async with self.user_storage.get_connection() as conn:
                await conn.execute(
                    """
                    UPDATE support_tickets 
                       SET status = $1,
                           updated_at = NOW()
                     WHERE ticket_id = $2
                    """,
                    new_status,
                    ticket_id,
                )
                return True
        except Exception as e:
            logger.error(f"❌ Failed to update ticket {ticket_id} status: {e}")
            return False
