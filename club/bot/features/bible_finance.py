"""Deep link /start finplan — PDF плана чтения «Библия и финансы».

Воронка целиком:

    1. человек жмёт ссылку          -> сразу PDF (как и было)
    2. через 2 минуты               -> первый вопрос        (ФИН-4)
    3. ответил                      -> второй вопрос        (ФИН-4)
    4. ответил                      -> отклик + клуб        (ФИН-3)
    5. через 10 минут после файла   -> клуб, если до разговора не дошли

Правило, из которого всё остальное: файл человек получает всегда и сразу.
Вопросы ничего не запирают — ссылка обещает план, и обещание выполняется
на входе, а не в конце разговора.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.features.base import BaseFeature
from bot.filters import PRIVATE_INLINE_CALLBACK_ONLY
from bot.services.gift_application_eligibility import user_had_any_license
from bot.states import BibleFinanceStates
from bot.texts import media_file_ids as media_ids
from bot.texts import ru_bible_finance as txt
from config import config

logger = logging.getLogger(__name__)

# Ключ в FSM-данных: приглашение в клуб уже отправлено. Нужен, чтобы человек
# не получил его дважды — и из разговора, и из отложенной подстраховки.
_CLUB_SENT_KEY = "finplan_club_sent"
_SOURCE_KEY = "finplan_source"


def configured_finplan_pdf_file_id() -> str:
    return (getattr(media_ids, "BIBLE_FINANCE_PDF_FILE_ID", "") or "").strip()


def build_finplan_deeplink(bot_username: str, *, source: str = "club") -> str:
    """Ссылка на выдачу плана.

    По умолчанию — клубная метка: этой же функцией собирается кнопка в посте
    клубной группы (``scripts/post_finplan_topic.py``), и менять её ключ
    нельзя, иначе клубный трафик начнёт считаться как Instagram.
    Для шапки профиля явно: ``source="ig"``.
    """
    username = (bot_username or "").lstrip("@")
    param = (
        txt.START_PARAM_FINPLAN_IG if source == "ig" else txt.START_PARAM_FINPLAN
    )
    return f"https://t.me/{username}?start={param}"


class BibleFinanceFeature(BaseFeature):
    name = "bible_finance"

    def __init__(self, user_storage, feature_manager=None):
        super().__init__()
        self.user_storage = user_storage
        self.feature_manager = feature_manager
        self._tasks: set[asyncio.Task] = set()

    def register_handlers(self, dp: Dispatcher) -> None:
        """Вход — через /start в онбординге; здесь только кнопки."""
        dp.callback_query.register(
            self._cb_open_club,
            (F.data == txt.CB_FINPLAN_GROUP) & PRIVATE_INLINE_CALLBACK_ONLY,
        )
        dp.callback_query.register(
            self._cb_show_tariffs,
            (F.data == txt.CB_FINPLAN_CLUB) & PRIVATE_INLINE_CALLBACK_ONLY,
        )

    async def teardown(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        logger.info("[%s] Фича остановлена", self.name)

    # ------------------------------------------------------------------ вход

    def _matched_source(self, param: str) -> Optional[str]:
        """Какая из меток сработала: finplan | finplan_ig."""
        p = (param or "").strip().lower()
        return p if p in txt.START_PARAMS_FINPLAN else None

    def _matches_start_param(self, param: str) -> bool:
        return self._matched_source(param) is not None

    async def try_open_from_start(
        self,
        message: Message,
        param: str,
        *,
        state: Optional[FSMContext] = None,
    ) -> bool:
        source = self._matched_source(param)
        if source is None:
            return False
        user = message.from_user
        if user is None or user.is_bot:
            return False

        fid = configured_finplan_pdf_file_id()
        if not fid:
            logger.warning("[%s] PDF file_id не задан", self.name)
            await message.answer(txt.SEND_FAILED_TEXT)
            return True

        delivered = False
        try:
            await message.answer_document(
                document=fid,
                caption=txt.PDF_CAPTION,
                parse_mode=ParseMode.HTML,
            )
            delivered = True
        except TelegramBadRequest as e:
            logger.warning("[%s] send pdf failed: %s", self.name, e.message)
            await message.answer(txt.SEND_FAILED_TEXT)
        except Exception as e:
            logger.warning("[%s] send pdf failed: %s", self.name, e)
            await message.answer(txt.SEND_FAILED_TEXT)

        await self._log(
            user.id,
            "plan_delivered" if delivered else "plan_failed",
            {"source": source},
        )
        logger.info(
            "[%s] finplan delivered user=%s source=%s ok=%s",
            self.name,
            user.id,
            source,
            delivered,
        )

        if delivered:
            self._schedule_followups(
                bot=message.bot,
                chat_id=message.chat.id,
                user_id=user.id,
                state=state,
                source=source,
            )
        return True

    # ------------------------------------------------------- отложенные шаги

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _schedule_followups(
        self,
        *,
        bot: Bot,
        chat_id: int,
        user_id: int,
        state: Optional[FSMContext],
        source: str,
    ) -> None:
        delivered_at = datetime.now(timezone.utc)
        if state is not None:
            self._spawn(
                self._ask_first_question_later(
                    bot=bot,
                    chat_id=chat_id,
                    user_id=user_id,
                    state=state,
                    source=source,
                    delivered_at=delivered_at,
                )
            )
        self._spawn(
            self._club_invite_later(
                bot=bot,
                chat_id=chat_id,
                user_id=user_id,
                state=state,
            )
        )

    async def _ask_first_question_later(
        self,
        *,
        bot: Bot,
        chat_id: int,
        user_id: int,
        state: FSMContext,
        source: str,
        delivered_at: datetime,
    ) -> None:
        try:
            await asyncio.sleep(txt.QUESTION_DELAY_SECONDS)
            # Человек уже сам о чём-то заговорил — не перебиваем и не забираем
            # его разговор под анкету: приглашение в клуб придёт отдельно.
            if await self._had_activity_since(user_id, delivered_at):
                logger.info(
                    "[%s] вопрос пропущен — user=%s уже пишет сам",
                    self.name,
                    user_id,
                )
                return
            await bot.send_message(
                chat_id, txt.QUESTION_1_HTML, parse_mode=ParseMode.HTML
            )
            await state.set_state(BibleFinanceStates.waiting_q1)
            await state.update_data(**{_SOURCE_KEY: source})
            await self._log(user_id, "q1_asked", {"source": source})
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("[%s] q1 uid=%s: %s", self.name, user_id, e)

    async def _club_invite_later(
        self,
        *,
        bot: Bot,
        chat_id: int,
        user_id: int,
        state: Optional[FSMContext],
    ) -> None:
        try:
            await asyncio.sleep(txt.CLUB_INVITE_DELAY_SECONDS)
            await self._send_club_branch(
                bot=bot, chat_id=chat_id, user_id=user_id, state=state, after="timeout"
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("[%s] club invite uid=%s: %s", self.name, user_id, e)

    async def _had_activity_since(self, user_id: int, since: datetime) -> bool:
        try:
            return bool(
                await self.user_storage.user_had_activity_since(user_id, since)
            )
        except Exception as e:
            logger.warning("[%s] activity check uid=%s: %s", self.name, user_id, e)
            return False

    # ----------------------------------------------------------- два вопроса

    async def handle_message(
        self, message: Message, state: FSMContext, text: str
    ) -> None:
        current = await state.get_state()
        answer = (text or "").strip()
        user_id = message.from_user.id

        if current == BibleFinanceStates.waiting_q1.state:
            await self._save_answer(user_id, answer, step="q1")
            await state.set_state(BibleFinanceStates.waiting_q2)
            await message.answer(txt.QUESTION_2_HTML, parse_mode=ParseMode.HTML)
            await self._log(user_id, "q1_answered", {"len": len(answer)})
            return

        if current == BibleFinanceStates.waiting_q2.state:
            await self._save_answer(user_id, answer, step="q2")
            await self._log(user_id, "q2_answered", {"len": len(answer)})
            await state.set_state(None)
            await message.answer(txt.AFTER_ANSWERS_HTML, parse_mode=ParseMode.HTML)
            await self._send_club_branch(
                bot=message.bot,
                chat_id=message.chat.id,
                user_id=user_id,
                state=state,
                after="dialog",
            )
            return

    async def _save_answer(self, user_id: int, answer: str, *, step: str) -> None:
        """Ответ ложится в stated_goals своими словами человека.

        Без модели: ценность ответа в формулировке, а пересказ её теряет.
        ``append_member_stated_goals_fragment`` сам создаёт профиль, лицензия
        для этого не нужна — иначе как раз у холодных лидов ничего бы не
        сохранялось.
        """
        if len(answer) < 5:
            return
        try:
            await self.user_storage.append_member_stated_goals_fragment(
                user_id, answer[:1000], source=f"finplan_{step}"
            )
        except Exception as e:
            logger.warning("[%s] save %s uid=%s: %s", self.name, step, user_id, e)

    # ------------------------------------------------------ приглашение в клуб

    async def _send_club_branch(
        self,
        *,
        bot: Bot,
        chat_id: int,
        user_id: int,
        state: Optional[FSMContext],
        after: str,
    ) -> None:
        if state is not None:
            try:
                data = await state.get_data()
                if data.get(_CLUB_SENT_KEY):
                    return
            except Exception:
                pass

        active = None
        try:
            active = await self.user_storage.get_user_active_license(user_id)
        except Exception as e:
            logger.warning("[%s] license uid=%s: %s", self.name, user_id, e)

        if active:
            branch = "active"
            text = txt.CLUB_ACTIVE_HTML
            keyboard = await self._group_keyboard(user_id)
        else:
            had = False
            try:
                had = await user_had_any_license(self.user_storage, user_id)
            except Exception as e:
                logger.warning("[%s] had license uid=%s: %s", self.name, user_id, e)
            if had:
                branch = "expired"
                text = txt.CLUB_EXPIRED_HTML
                await self._assign_return_promo(user_id)
                keyboard = self._tariffs_keyboard(txt.BTN_CLUB_EXPIRED)
            else:
                branch = "never"
                text = txt.CLUB_NEVER_HTML
                keyboard = self._tariffs_keyboard(txt.BTN_CLUB_NEVER)

        try:
            await bot.send_message(
                chat_id,
                text,
                reply_markup=keyboard,
                parse_mode=ParseMode.HTML,
            )
        except Exception as e:
            logger.warning("[%s] club branch uid=%s: %s", self.name, user_id, e)
            return

        if state is not None:
            try:
                await state.update_data(**{_CLUB_SENT_KEY: True})
            except Exception:
                pass
        await self._log(user_id, "club_offer_sent", {"branch": branch, "after": after})
        logger.info(
            "[%s] club offer user=%s branch=%s after=%s",
            self.name,
            user_id,
            branch,
            after,
        )

    async def _group_keyboard(self, user_id: int) -> Optional[InlineKeyboardMarkup]:
        """Для участника с доступом — ссылка в клуб общим механизмом."""
        if not self.feature_manager:
            return None
        try:
            club = self.feature_manager.get("club_group")
        except KeyError:
            return None
        try:
            url, kind = await club.get_group_link_for_user(user_id)
        except Exception as e:
            logger.warning("[%s] group link uid=%s: %s", self.name, user_id, e)
            return None
        if not url or kind in ("unconfigured", "no_license", "no_club", "error"):
            return None
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=txt.BTN_CLUB_ACTIVE, url=url)]
            ]
        )

    def _tariffs_keyboard(self, label: str) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=label, callback_data=txt.CB_FINPLAN_CLUB)]
            ]
        )

    async def _assign_return_promo(self, user_id: int) -> None:
        """Скидка для тех, у кого доступ был и закончился.

        GUID кампании берётся из настроек: кампанию создаёт админ в /promo,
        и пока GUID не прописан — ветка работает без скидки, по обычным ценам.
        """
        guid = (getattr(config, "FINPLAN_RETURN_PROMO_GUID", None) or "").strip()
        if not guid:
            return
        try:
            await self.user_storage.assign_user_promo_campaign(user_id, guid)
            await self._log(user_id, "return_promo_assigned", {"guid": guid})
        except Exception as e:
            logger.warning("[%s] promo uid=%s: %s", self.name, user_id, e)

    # -------------------------------------------------------------- колбэки

    async def _cb_show_tariffs(
        self, callback: CallbackQuery, state: FSMContext
    ) -> None:
        await callback.answer()
        if not callback.message or not callback.from_user:
            return
        await self._log(callback.from_user.id, "club_offer_clicked", {})
        if not self.feature_manager:
            return
        try:
            payment = self.feature_manager.get("payment")
        except KeyError:
            return
        await payment.show_tariffs(callback.message, state=state)

    async def _cb_open_club(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if callback.from_user:
            await self._log(callback.from_user.id, "club_open_clicked", {})

    # --------------------------------------------------------------- события

    async def _log(self, user_id: int, event_type: str, data: dict) -> None:
        try:
            await self.user_storage.log_interaction(
                user_id=user_id,
                event_category="bible_finance",
                event_type=event_type,
                data=data,
                source="bible_finance",
                outcome="success",
            )
        except Exception as e:
            logger.debug("[%s] log %s uid=%s: %s", self.name, event_type, user_id, e)
