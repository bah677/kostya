"""Тексты (RU) для доски добрых дел."""

from __future__ import annotations

import html
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from bot.utils.telegram_html import sanitize_telegram_html

# --- Главный экран ---

HUB_TITLE_HTML = (
    "<b>💫 Доска добрых дел</b>\n\n"
    "Здесь участник клуба может попросить поддержку, а любой — откликнуться и помочь.\n\n"
    "Прямых сборов и переводов на карту здесь нет: в клубе люди из разных стран, "
    "и такие переводы могут нарушать законы тех стран, где живут участники.\n\n"
    "Просьбу может оставить участник с <b>активной подпиской</b>, откликнуться — любой. "
    "Каждая просьба проходит <b>модерацию</b>, обычно в течение суток.\n\n"
    "Просим относиться друг к другу с любовью и уважением 🙏\n\n"
    "<blockquote>Носите бремя друг друга, и таким образом исполните закон Христов.\n\n"
    "<i>(Гал. 6:2)</i></blockquote>"
)

HUB_GIFT_HINT_HTML = (
    "Хочешь подарить продление конкретному человеку — не через общую доску? "
    "Нажми кнопку ниже."
)

BTN_REQUESTER = "🙏 Попросить помощь"
BTN_DONOR = "🎁 Откликнуться и помочь"
BTN_MY_WISHES = "📋 Мои просьбы"
BTN_MY_DONATIONS = "🤝 Мои отклики"
BTN_OTHER_WISHES = "🎁 Другие просьбы"
BTN_GENEROSITY = "⭐ Рейтинг щедрости"
BTN_TAKE = "✨ ИСПОЛНИТЬ ЖЕЛАНИЕ"
BTN_BACK_HUB = "◀️ Назад"
BTN_MAIN_MENU = "🏠 Главное меню"
BTN_GIFT_SPECIFIC_PERSON = "🎁 Подарить конкретному человеку"

# --- Создание просьбы ---

CHOOSE_TYPE_HTML = (
    "<b>Что тебе нужно?</b>\n\n"
    "• <b>Продление в клубе</b> — даритель оплатит твоё участие\n"
    "• <b>Другая помощь</b> — поддержка делом, временем, советом"
)

BTN_TYPE_SUBSCRIPTION = "📅 Продлить участие в клубе"
BTN_TYPE_OTHER = "💬 Другая просьба о помощи"

CHOOSE_ANON_HTML = (
    "<b>Показывать ваше имя дарителям?</b>\n\n"
    "Если выберете «Анонимно», в общем списке просьба будет без имени."
)

BTN_ANON_YES = "🕶 Анонимно"
BTN_ANON_NO = "👤 От своего имени"

MODERATION_PROMPT_HTML = (
    "<b>📝 Текст просьбы</b>\n\n"
    "Опишите, что вам нужно — <b>одним сообщением</b> (до 1500 символов).\n\n"
    "После отправки просьба уйдёт на модерацию."
)

MODERATION_PROMPT_SUBSCRIPTION_HTML = (
    "<b>📝 Просьба о продлении в клубе</b>\n\n"
    "Напишите <b>одним сообщением</b> (до 1500 символов):\n"
    "• на какой срок просите продлить участие (например, 1 месяц, 3 месяца)\n"
    "• почему сейчас нужна помощь — коротко и по делу\n\n"
    "После отправки просьба уйдёт на модерацию."
)

MODERATION_PROMPT_OTHER_HTML = MODERATION_PROMPT_HTML

BTN_GO_PAYMENT = "💳 Оплатить участие в клубе"

ERR_DESC_TOO_SHORT = "❌ Опишите просьбу чуть подробнее — минимум 10 символов."
ERR_DESC_TOO_LONG = "❌ Слишком длинный текст. Сократите до 1500 символов."
ERR_SESSION_EXPIRED = "❌ Сессия устарела. Начните снова: /menu → Доска добрых дел."
ERR_CREATE_FAILED = "❌ Не удалось создать просьбу. Попробуйте позже."

CREATED_PENDING_HTML = (
    "✅ <b>Просьба отправлена на модерацию</b>\n\n"
    "Мы проверим текст и опубликуем в общем списке — или напишем причину отказа.\n\n"
    "<blockquote>Всякое даяние доброе и всякий дар совершенный нисходит свыше, "
    "от Отца светов.\n\n"
    "<i>(Иак. 1:17)</i></blockquote>"
)

LIMIT_REACHED_HTML = (
    "<b>Лимит активных просьб</b>\n\n"
    "У вас уже есть максимум активных заявок.\n\n"
    "Дождитесь завершения или отмените одну из них в разделе «Мои просьбы»."
)

NOT_MEMBER_HTML = (
    "<b>Только для участников клуба</b>\n\n"
    "Оставлять просьбы могут только действующие участники "
    "с <b>активной подпиской</b>.\n\n"
    "Вы можете <b>оплатить участие в клубе</b> — после активации подписки "
    "сможете попросить помощь здесь."
)

# T3: реквизиты / карта в тексте
CARD_BLOCKED_HTML = (
    "Мы не можем опубликовать просьбу с номером карты или реквизитами "
    "для перевода — на доске нет денежных сборов.\n\n"
    "Но помощь бывает разной. Если сейчас нечем платить за участие в клубе — "
    "попроси продлить подписку, это здесь работает чаще всего."
)
BTN_ASK_EXTENSION = "📅 Попросить продление"
BTN_EDIT_DESC = "✏️ Изменить текст"

# T4: уже есть pending на модерации
PENDING_EXISTS_HTML = (
    "Твоя просьба от {date} ещё на модерации — мы её не потеряли.\n\n"
    "Дождись ответа или отмени её, если передумал(а)."
)
BTN_CANCEL_AND_NEW = "🗑 Отменить и создать новую"
BTN_WAIT_MODERATION = "👌 Хорошо, подожду"

# T6–T10 и кнопки к ним
NO_DONOR_YET_HTML = (
    "Твоя просьба всё ещё в списке — пока никто не откликнулся.\n\n"
    "Мы напомним о ней в группе ещё раз. Иногда нужно просто немного подождать."
)

DONOR_REMIND_HTML = (
    "Напоминаем: ты откликнулся(ась) на просьбу «{title}».\n\n"
    "Если всё получается — отметь, когда будет сделано. "
    "Если передумал(а) или не выходит, просто верни просьбу в список, это нормально."
)

DONOR_TIMEOUT_RETURNED_HTML = (
    "Просьба «{title}» вернулась в общий список — прошли сутки.\n\n"
    "Ничего страшного. Если захочешь вернуться к ней, она снова открыта."
)

DONOR_CANCELLED_BY_REQUESTER_HTML = (
    "Просьба «{title}», на которую ты откликнулся(ась), отменена автором.\n\n"
    "Если вы уже договорились и это недоразумение — напиши ему."
)

CONFIRM_CANCEL_TAKEN_HTML = (
    "За твою просьбу уже взялся человек, он собирается помочь.\n\n"
    "Точно отменить?"
)

BTN_CONFIRM_CANCEL = "Да, отменить"
BTN_KEEP_WISH = "Нет, оставить"
BTN_DONE_MARK = "✅ Готово"
BTN_RETURN_POOL = "↩️ Вернуть в список"
BTN_WRITE_REQUESTER = "💬 Написать"

# --- Пул и список ---

POOL_TITLE_HTML = (
    "<b>🎁 Открытые просьбы — ждут дарителя</b>\n\n"
    "Здесь только <b>открытые</b> просьбы участников клуба, на которые ещё никто не откликнулся.\n\n"
    "Просьбы, которые уже <b>в работе у другого дарителя</b>, или <b>завершены</b>, "
    "в этом списке <b>не показываются</b>.\n\n"
    "Если готовы помочь — выберите просьбу и нажмите «ИСПОЛНИТЬ ЖЕЛАНИЕ»."
)

def pool_empty_html() -> str:
    """Пустая доска — не тупик, а повод рассказать про ангельский взнос.

    Раньше здесь было «загляните позже», и человек уходил ни с чем. При этом
    ангельский взнос — единственный способ помочь, когда открытых просьб нет:
    он не привязан к конкретной просьбе и расходится по тем, у кого доступ
    заканчивается на днях. За четыре месяца им воспользовался один человек —
    похоже, о нём просто не знают.
    """
    from bot.services.angel_pool_service import MIN_AMOUNT_RUB

    min_rub = f"{MIN_AMOUNT_RUB:,}".replace(",", " ")
    return (
        "<b>🎁 Откликнуться и помочь</b>\n\n"
        "Сейчас нет открытых просьб — все разобраны 🙏\n\n"
        "<b>Но помочь всё равно можно — стать ангелом.</b>\n\n"
        f"Вы вносите одним платежом сумму от <b>{min_rub} ₽</b>, мы делим её "
        "на месячные продления клуба и дарим их тем, у кого участие "
        "заканчивается в ближайшие дни. Получателей выбирает случай — тот, "
        "кто ещё ни разу не получал, имеет больше шансов.\n\n"
        "Имён получателей никто не узнает, в клубе мы объявляем только общий "
        "итог. Так помощь приходит к тем, кто не решился попросить.\n\n"
        "<blockquote>Кто имеет достаток в мире, но, видя брата своего в нужде, "
        "затворяет от него свое милосердие, — как пребывает в том любовь Божия?\n\n"
        "<i>(1 Ин. 3:17)</i></blockquote>"
    )


#: Совместимость: часть кода могла обращаться к константе.
POOL_EMPTY_HTML = pool_empty_html()

MY_WISHES_EMPTY_HTML = (
    "<b>📋 Мои просьбы</b>\n\n"
    "У вас пока нет просьб.\n\n"
    "Чтобы создать — нажмите «Попросить помощь»."
)

MY_WISHES_TITLE_HTML = "<b>📋 Мои просьбы</b>\n\nВыберите, чтобы посмотреть статус:"

MY_DONATIONS_TITLE_HTML = (
    "<b>🤝 Мои отклики</b>\n\n"
    "Здесь просьбы, которые вы взяли в работу как даритель."
)

BTN_MY_DONATIONS_ACTIVE = "⏳ В работе"
BTN_MY_DONATIONS_DONE = "✅ Завершённые"

MY_DONATIONS_ACTIVE_TITLE_HTML = (
    "<b>⏳ В работе</b>\n\n"
    "Просьбы, которые вы сейчас помогаете выполнить:"
)

MY_DONATIONS_DONE_TITLE_HTML = (
    "<b>✅ Завершённые</b>\n\n"
    "Просьбы, по которым помощь подтверждена:"
)

MY_DONATIONS_EMPTY_ACTIVE_HTML = (
    "<b>⏳ В работе</b>\n\n"
    "Сейчас нет активных откликов.\n\n"
    "Откройте «Откликнуться и помочь» в меню доски."
)

MY_DONATIONS_EMPTY_DONE_HTML = (
    "<b>✅ Завершённые</b>\n\n"
    "Пока нет завершённых откликов."
)

ERR_WISH_NOT_FOUND = "❌ Просьба не найдена."

# --- Действия дарителя / просителя ---

BTN_RELEASE = "↩️ Отказаться от просьбы"
BTN_GIFT_SUB = "🎁 Подарить продление"
BTN_MARK_DONE = "✅ Помощь оказана"
BTN_CONFIRM = "✅ Подтверждаю, помощь получена"
BTN_DISPUTE = "⚠️ Есть проблема"
BTN_CANCEL_WISH = "🗑 Отменить просьбу"
BTN_ASK_CLARIFY = "💬 Уточнить детали"
BTN_REPLY_CLARIFY = "💬 Ответить дарителю"

ERR_DONOR_BUSY = (
    "❌ У вас уже есть просьба в работе.\n\n"
    "Сначала завершите её или откажитесь от текущей."
)
ERR_TAKE_FAILED = (
    "❌ Не удалось взять просьбу.\n\n"
    "Возможно, её уже взял другой даритель."
)
ERR_RELEASE_FAILED = "❌ Не удалось отказаться. Попробуйте позже."
ERR_GIFT_UNAVAILABLE = "❌ Подарок продления временно недоступен. Попробуйте позже."
ERR_MARK_DONE_FAILED = "❌ Не удалось отметить выполнение. Попробуйте позже."
ERR_CONFIRM_FAILED = "❌ Не удалось подтвердить. Попробуйте позже."
ERR_CANCEL_FAILED = "❌ Не удалось отменить просьбу. Попробуйте позже."

TAKEN_OK_SUBSCRIPTION_HTML = (
    "<b>🤝 Вы взяли просьбу о продлении</b>\n\n"
    "Оплатите подарок кнопкой ниже — после успешной оплаты просьба "
    "завершится автоматически, подтверждения не нужны."
)

TAKEN_OK_OTHER_HTML = (
    "<b>🤝 Вы взяли просьбу в работу</b>\n\n"
    "<b>Как дальше:</b>\n"
    "1. Свяжитесь с автором просьбы (личка или кнопка «Уточнить детали»)\n"
    "2. Окажите помощь\n"
    "3. Нажмите «Помощь оказана» — автор подтвердит получение\n\n"
    "Если нужны детали — используйте «Уточнить детали»."
)

MARK_DONE_OK_HTML = (
    "✅ <b>Отмечено</b>\n\n"
    "Ждём подтверждения от автора просьбы."
)

DONE_PENDING_REQUESTER_HTML = (
    "<b>Даритель отметил, что помощь оказана</b>\n\n"
    "Подтвердите, что всё получили — или сообщите, если есть проблема."
)

DISPUTE_OK_HTML = (
    "⚠️ <b>Просьба снова в общем списке</b>\n\n"
    "Мы уведомили администраторов. При необходимости напишите в поддержку."
)

ERR_DISPUTE_FAILED = "❌ Не удалось сообщить о проблеме. Попробуйте из карточки просьбы."

COMPLETED_HTML = (
    "<b>🎉 Просьба завершена</b>\n\n"
    "Спасибо, что делитесь добром! Оцените щедрость дарителя:\n\n"
    "<blockquote>Каждый уделяй по мере изобилия сердца своего, "
    "не с огорчением и не с принуждением; ибо доброхотно дающего любит Бог.\n\n"
    "<i>(2 Кор. 9:7)</i></blockquote>"
)

RATING_THANKS_HTML = "<b>Спасибо за оценку!</b> 🙏"

CLARIFY_DM_HTML = (
    "<b>💬 Уточнить детали</b>\n\n"
    "Автор просьбы не скрывал имя — лучше написать ему <b>напрямую в Telegram</b>:\n\n"
    "{contact}\n\n"
    "Так вы быстрее договоритесь о деталях помощи."
)

CLARIFY_ANON_PROMPT_HTML = (
    "<b>💬 Вопрос автору просьбы</b>\n\n"
    "Просьба анонимная — напишите <b>одним сообщением</b>, что нужно уточнить. "
    "Бот перешлёт автору <b>без вашего имени</b>."
)

CLARIFY_REPLY_PROMPT_HTML = (
    "<b>💬 Ответ дарителю</b>\n\n"
    "Напишите <b>одним сообщением</b> — бот перешлёт дарителю "
    "<b>без раскрытия вашего имени</b>."
)

CLARIFY_SENT_DONOR_HTML = "✅ Вопрос отправлен автору просьбы."
CLARIFY_SENT_REQUESTER_HTML = "✅ Ответ отправлен дарителю."

ERR_CLARIFY_TOO_SHORT = "❌ Напишите чуть подробнее — минимум 3 символа."
ERR_CLARIFY_NOT_ALLOWED = "❌ Сейчас нельзя отправить сообщение по этой просьбе."

ERR_RATING_ALREADY = "❌ Оценка уже была поставлена или просьба ещё не завершена."

# --- Уведомления пользователям ---

NOTIFY_TAKEN_REQUESTER_HTML = (
    "<b>🤝 Кто-то взял вашу просьбу в работу</b>\n\n"
    "{wish_summary}\n\n"
    "Скоро с вами свяжутся. Если в просьбе указаны контакты — "
    "даритель может написать напрямую."
)


def wish_summary_html(wish: Dict[str, Any], *, desc_max_len: int = 350) -> str:
    """Краткое описание просьбы для уведомлений и списков."""
    gtype = GIFT_TYPE_LABELS.get(wish.get("gift_type") or "", wish.get("gift_type"))
    label = wish_button_label(wish)
    desc = sanitize_telegram_html(str(wish.get("description") or ""))
    if len(desc) > desc_max_len:
        desc = desc[: desc_max_len - 1] + "…"
    return (
        f"<b>{escape(str(label))}</b> — {escape(str(gtype))}\n"
        f"<blockquote>{desc}</blockquote>"
    )


def notify_dispute_donor_html(wish: Dict[str, Any]) -> str:
    return NOTIFY_DISPUTE_DONOR_HTML.format(
        wish_summary=wish_summary_html(wish),
    )


def clarify_to_requester_html(wish_id: int, text: str) -> str:
    body = sanitize_telegram_html(text)
    return (
        "<b>💬 Вопрос по вашей просьбе</b>\n\n"
        "Даритель спрашивает <b>анонимно</b>:\n\n"
        f"<blockquote>{body}</blockquote>\n\n"
        "Ответьте кнопкой ниже — бот перешлёт дарителю без вашего имени."
    )


def clarify_to_donor_html(wish_id: int, text: str) -> str:
    body = sanitize_telegram_html(text)
    return (
        "<b>💬 Ответ по вашей просьбе</b>\n\n"
        f"<blockquote>{body}</blockquote>"
    )


def clarify_dm_contact_html(requester: Dict[str, Any]) -> str:
    un = (requester.get("username") or "").strip()
    fn = (requester.get("first_name") or "").strip()
    if un:
        return f"<a href=\"https://t.me/{escape(un)}\">@{escape(un)}</a>"
    if fn:
        return f"<b>{escape(fn)}</b> (напишите в личку по имени в Telegram)"
    return "<b>автору просьбы</b> (напишите в личку в Telegram)"


def notify_taken_requester_html(wish: Dict[str, Any]) -> str:
    return NOTIFY_TAKEN_REQUESTER_HTML.format(
        wish_summary=wish_summary_html(wish),
    )


NOTIFY_APPROVED_REQUESTER_HTML = (
    "Твоя просьба опубликована 🙏\n\n"
    "Она появилась в общем списке и в группе клуба. "
    "Как только кто-то откликнется — сразу напишем."
)

NOTIFY_DONOR_CONFIRMED_HTML = (
    "<b>🎉 Автор просьбы подтвердил получение помощи</b>\n\n"
    "Спасибо за доброе дело! 🙏"
)

NOTIFY_DONOR_SUB_COMPLETED_HTML = (
    "<b>🎉 Продление в клубе оплачено</b>\n\n"
    "Просьба о продлении завершена автоматически. Спасибо за доброе дело! 🙏"
)

NOTIFY_DISPUTE_DONOR_HTML = (
    "<b>⚠️ Автор просьбы сообщил о проблеме</b>\n\n"
    "{wish_summary}\n\n"
    "Просьба снова в общем списке. При необходимости свяжитесь с поддержкой."
)

NOTIFY_TAKEN_TIMEOUT_HTML = (
    "<b>⏳ Даритель не завершил просьбу в срок</b>\n\n"
    "Просьба снова доступна в общем списке для других дарителей."
)

REJECT_NOTIFY_HTML = (
    "<b>❌ Просьба не прошла модерацию</b>\n\n"
    "<b>Комментарий:</b> {reason}"
)


def reject_notify_html(reason: str) -> str:
    return REJECT_NOTIFY_HTML.format(reason=escape(reason))


# --- Админ ---

BTN_ADM_APPROVE = "✅ Одобрить"
BTN_ADM_REJECT = "❌ Отказать"

MODERATION_NEW_HEADER_HTML = "<b>🆕 Новая просьба на модерацию</b>"

ADM_RESOLVED_APPROVED = "✅ Одобрено"
ADM_RESOLVED_REJECTED = "❌ Отклонено"

ADM_EVENT_TAKEN = "Взята дарителем"
ADM_EVENT_RELEASED = "Даритель отказался"
ADM_EVENT_DONE_PENDING = "Даритель отметил выполнение"
ADM_EVENT_COMPLETED = "Завершена"
ADM_EVENT_DISPUTE = "Автор просьбы сообщил о проблеме — снова в пуле"
ADM_EVENT_CANCELLED = "Отменена автором просьбы"
ADM_EVENT_APPROVED = "Одобрена → в общем списке"
ADM_EVENT_REJECTED = "Отклонена"
ADM_EVENT_EXPIRED = "Истекла (авто)"
ADM_EVENT_ADMIN_REOPENED = "Возвращена в общий пул (админ)"

NOTIFY_ADMIN_REOPENED_REQUESTER_HTML = (
    "<b>💫 Ваша просьба снова на доске добрых дел</b>\n\n"
    "Прежний даритель не завершил помощь — просьба снова доступна "
    "другим участникам клуба. Мы опубликовали её в группе как новую."
)
NOTIFY_ADMIN_REOPENED_DONOR_HTML = (
    "<b>↩️ Просьба возвращена в общий пул</b>\n\n"
    "Просьба #{wish_id} снова открыта для других дарителей — "
    "оплата или помощь не были завершены в срок."
)

def admin_event_taken_timeout(timeout_hours: int) -> str:
    return f"Таймаут {timeout_hours} ч. → снова в пуле"


ADM_NO_ACCESS = "⛔ Нет доступа"
ADM_APPROVED_OK = "✅ Одобрено"
ADM_ALREADY_HANDLED = "Уже обработано"
ADM_REJECT_PROMPT = (
    "Напишите <b>причину отказа</b> для просьбы #{wish_id} одним сообщением:"
)
ADM_REJECT_REASON_SHORT = "❌ Причина слишком короткая. Напишите подробнее."
ADM_REJECT_FAILED = "❌ Не удалось отклонить — возможно, заявка уже обработана."
ADM_REJECT_DONE = "✅ Просьба #{wish_id} отклонена, автор уведомлён."

ADM_MODERATION_REMIND_HTML = (
    "<b>⏳ Напоминание: просьба ждёт модерации</b>\n\n"
    "Просьба #{wish_id} без решения уже дольше обычного. "
    "Одобри или отклони кнопками ниже."
)
ADM_MODERATION_OVERDUE_HTML = (
    "<b>🔴 Просрочено: модерация &gt; 24 ч</b>\n\n"
    "Просьба #{wish_id} всё ещё в pending. Нужно решение."
)

# --- Дайджест / живой пост ---

DIGEST_HEADER_HTML = (
    "<b>💫 На доске добрых дел — новые просьбы</b> ({count})\n\n"
    "Участники клуба ждут дарителя. Откликнитесь в меню — поможем связаться."
)
DIGEST_SINGLE_POST_HEADER_HTML = (
    "<b>💫 Новая просьба на доске добрых дел</b>\n\n"
    "Участник клуба ждёт дарителя — можно откликнуться через меню."
)
GROUP_REMINDER_HEADER_HTML = (
    "<b>🙏 Чья-то мечта всё ещё ждёт своего ангела</b>\n\n"
    "Просьба уже несколько дней открыта — если можете помочь, откликнитесь через меню."
)
DIGEST_LINK_BOARD = "💫 Открыть доску добрых дел"
DIGEST_LINK_RESPOND = "Откликнуться"
DIGEST_RESPOND_HINT = "меню → Доска добрых дел → Откликнуться и помочь"

DIGEST_STATUS_OPEN_HEADER = "🟢 Ищут дарителя"
DIGEST_STATUS_TAKEN_LINE = "Даритель нашёлся. Спасибо!"
DIGEST_STATUS_TAKEN_HEADER = "🤝 Уже откликнулись"
DIGEST_STATUS_COMPLETED_HEADER = "✨ Исполнено"
DIGEST_STATUS_COMPLETED_LINE = (
    "Просьба закрыта. Спасибо всем, кто откликается!"
)
DIGEST_STATUS_REMOVED_HEADER = "⚪️ Просьба снята"

PINNED_BOARD_INTRO_HTML = (
    "<b>💫 Доска добрых дел</b>\n\n"
    "Здесь участники клуба просят поддержку, а другие откликаются и помогают.\n\n"
    "Прямых сборов и переводов на карту здесь нет: в клубе люди из разных стран, "
    "и такие переводы могут нарушать законы тех стран, где живут участники.\n\n"
    "Открыть доску: {board_link}"
)

PASSIVE_COMPLETED_BANNER_HTML = (
    "<b>✨ Это желание уже исполнил кто-то другой</b>\n\n"
    "Просьба завершена — можно откликнуться на другие открытые просьбы."
)

PASSIVE_TAKEN_BANNER_HTML = (
    "<b>🤝 С этой просьбой уже помогает другой даритель</b>\n\n"
    "Откликнуться на неё уже нельзя — выберите другую из списка."
)

PASSIVE_DONE_PENDING_BANNER_HTML = (
    "<b>⏳ Помощь по этой просьбе уже оказывается</b>\n\n"
    "Ждём подтверждения от автора — пока можно помочь с другими просьбами."
)

GROUP_FULFILLED_REPLY_INTRO_HTML = (
    "<b>✨ Чья-то мечта исполнилась.</b>\n\n"
    "Просьба выполнена. Спасибо всем, кто откликается и помогает!"
)

GROUP_FULFILLED_SCRIPTURE_QUOTES = (
    (
        "<blockquote>Блажен человек, который умный, и бедного судит, "
        "нежели того, кто тщеславится и в то же время опустошает себя.\n\n"
        "<i>(Притч. 28:27)</i></blockquote>"
    ),
    (
        "<blockquote>Просите, и дано будет вам; ищите, и найдёте; стучите, "
        "и отворят вам.\n\n"
        "<i>(Мф. 7:7)</i></blockquote>"
    ),
    (
        "<blockquote>Ибо Бог не неправеден, чтобы забыть дело ваше и любовь, "
        "какую вы оказали во имя Его, послужив святым и ещё служа.\n\n"
        "<i>(Евр. 6:10)</i></blockquote>"
    ),
    (
        "<blockquote>Раздели хлеб твой с голодным, и бездомных и странников "
        "введи в дом; когда увидишь нагого, одень его, и от единокровного "
        "твоего не отвращайся.\n\n"
        "<i>(Ис. 58:7)</i></blockquote>"
    ),
)

# --- Карточка просьбы ---

GIFT_TYPE_LABELS = {
    "subscription": "Продление участия в клубе",
    "other": "Другая просьба о помощи",
    "immaterial": "Другая просьба о помощи",
}

STATUS_LABELS = {
    "pending_moderation": "На модерации",
    "rejected": "Отклонена",
    "open": "В общем списке",
    "taken": "Кто-то другой помогает",
    "done_pending": "Ждёт подтверждения",
    "completed": "Завершена",
    "cancelled": "Отменена",
    "expired": "Истекла",
}

STATUS_TAKEN_BY_YOU = "Вы помогаете"
STATUS_TAKEN_BY_OTHER = "Кто-то другой помогает"
STATUS_DONE_PENDING_YOURS = "Ждёт вашего подтверждения"
STATUS_DONE_PENDING_WAIT = "Ждём подтверждения автора"

CARD_LABEL_TYPE = "Тип"
CARD_LABEL_REQUESTER = "Автор просьбы"
CARD_LABEL_REQUESTER_ANON = "анонимно"
CARD_VIEWER_HEADING = "Просьба о помощи"
CARD_LABEL_LIST_UNTIL = "В общем списке до"
CARD_TITLE = "Просьба #{id}"
GENEROSITY_NEW_DONOR = "Новый даритель"

GENEROSITY_TITLE_HTML = (
    "<b>⭐ Рейтинг щедрости</b>\n\n"
    "После завершённой просьбы автор может оценить дарителя от 1 до 5 звёзд.\n"
    "Ниже — обобщённая статистика <b>без имён</b>.\n\n"
    "<blockquote>Каждый уделяй по мере изобилия сердца своего, "
    "не с огорчением и не с принуждением; ибо доброхотно дающего любит Бог.\n\n"
    "<i>(2 Кор. 9:7)</i></blockquote>"
)

GENEROSITY_EMPTY_HTML = (
    "<b>⭐ Рейтинг щедрости</b>\n\n"
    "Пока нет завершённых добрых дел с оценками — загляните позже."
)


def escape(text: str) -> str:
    return html.escape(text or "", quote=False)


def display_name(user: Dict[str, Any]) -> str:
    fn = (user.get("first_name") or "").strip()
    ln = (user.get("last_name") or "").strip()
    full = f"{fn} {ln}".strip()
    un = (user.get("username") or "").strip()
    if full and un:
        return f"{full} (@{un})"
    if full:
        return full
    if un:
        return f"@{un}"
    return f"ID {user.get('user_id')}"


def generosity_line(stats: Dict[str, Any]) -> str:
    count = int(stats.get("wishes_completed_as_donor") or 0)
    rating_count = int(stats.get("rating_count") or 0)
    rating_sum = int(stats.get("rating_sum") or 0)
    if count == 0 and rating_count == 0:
        return GENEROSITY_NEW_DONOR
    parts = [f"помог {count} раз"]
    if rating_count > 0:
        avg = rating_sum / rating_count
        parts.append(f"⭐ {avg:.1f} ({rating_count})")
    return ", ".join(parts)


def status_label_for_viewer(
    wish: Dict[str, Any], viewer_user_id: Optional[int] = None
) -> str:
    """Статус с учётом того, кто смотрит (вы помогаете / кто-то другой)."""
    status = wish.get("status") or ""
    viewer = int(viewer_user_id or 0)
    donor_id = wish.get("donor_user_id")
    requester_id = int(wish.get("requester_user_id") or 0)

    if status == "taken":
        if donor_id and int(donor_id) == viewer:
            return STATUS_TAKEN_BY_YOU
        return STATUS_TAKEN_BY_OTHER

    if status == "done_pending":
        if viewer == requester_id:
            return STATUS_DONE_PENDING_YOURS
        if donor_id and int(donor_id) == viewer:
            return STATUS_DONE_PENDING_WAIT

    return STATUS_LABELS.get(status, status)


def is_passive_wish_viewer(
    wish: Dict[str, Any], viewer_user_id: Optional[int] = None
) -> bool:
    """Сторонний зритель: просьба уже не в пуле и он не автор и не даритель."""
    status = wish.get("status") or ""
    if status == "open":
        return False
    viewer = int(viewer_user_id or 0)
    requester_id = int(wish.get("requester_user_id") or 0)
    donor_id = wish.get("donor_user_id")
    if viewer == requester_id:
        return False
    if donor_id and int(donor_id) == viewer:
        return False
    return status in ("taken", "done_pending", "completed")


def passive_wish_banner_html(wish: Dict[str, Any]) -> str:
    status = wish.get("status") or ""
    if status == "completed":
        return PASSIVE_COMPLETED_BANNER_HTML
    if status == "taken":
        return PASSIVE_TAKEN_BANNER_HTML
    if status == "done_pending":
        return PASSIVE_DONE_PENDING_BANNER_HTML
    return ""


def wish_card_with_passive_banner(
    wish: Dict[str, Any],
    card_html: str,
    *,
    viewer_user_id: Optional[int] = None,
) -> str:
    if not is_passive_wish_viewer(wish, viewer_user_id):
        return card_html
    banner = passive_wish_banner_html(wish)
    if not banner:
        return card_html
    return f"{banner}\n\n━━━━━━━━━━━━━━━━━━━━━\n\n{card_html}"


def group_fulfilled_reply_html(wish_id: int) -> str:
    quotes = GROUP_FULFILLED_SCRIPTURE_QUOTES
    quote = quotes[wish_id % len(quotes)] if quotes else ""
    if quote:
        return f"{GROUP_FULFILLED_REPLY_INTRO_HTML}\n\n{quote}"
    return GROUP_FULFILLED_REPLY_INTRO_HTML


def digest_single_post_html(
    wish: Dict[str, Any], *, respond_url: str = ""
) -> str:
    return (
        f"{DIGEST_SINGLE_POST_HEADER_HTML}\n\n"
        f"{digest_item_html(wish, respond_url=respond_url)}"
    )


def group_reminder_post_html(
    wish: Dict[str, Any], *, respond_url: str = ""
) -> str:
    return (
        f"{GROUP_REMINDER_HEADER_HTML}\n\n"
        f"{digest_item_html(wish, respond_url=respond_url)}"
    )


def _digest_wish_body_html(wish: Dict[str, Any]) -> str:
    """Текст просьбы без кнопки отклика — для живого поста."""
    gtype = GIFT_TYPE_LABELS.get(wish.get("gift_type") or "", wish.get("gift_type"))
    label = wish_button_label(wish)
    desc = sanitize_telegram_html(str(wish.get("description") or ""))
    if len(desc) > 400:
        desc = desc[:397] + "…"
    anon = (
        CARD_LABEL_REQUESTER_ANON
        if wish.get("is_anonymous")
        else "от имени участника"
    )
    return (
        f"<b>{escape(label)}</b>\n"
        f"<i>{escape(str(gtype))} · {escape(anon)}</i>\n"
        f"<blockquote>{desc}</blockquote>"
    )


def digest_live_post_html(
    wish: Dict[str, Any],
    *,
    status: Optional[str] = None,
    respond_url: str = "",
) -> str:
    """Тело поста в теме дайджеста по статусу (open/taken/completed/cancelled/expired)."""
    st = (status or wish.get("status") or "open").strip().lower()
    body = _digest_wish_body_html(wish)

    if st == "open":
        url = (respond_url or "").strip()
        if url:
            respond_line = f'<a href="{escape(url)}">{escape(DIGEST_LINK_RESPOND)}</a>'
        else:
            respond_line = f"Откликнуться: {escape(DIGEST_RESPOND_HINT)}"
        return f"{DIGEST_STATUS_OPEN_HEADER}\n\n{body}\n\n{respond_line}"

    if st in ("taken", "done_pending"):
        return (
            f"{DIGEST_STATUS_TAKEN_HEADER}\n\n"
            f"{body}\n\n"
            f"{DIGEST_STATUS_TAKEN_LINE}"
        )

    if st == "completed":
        return (
            f"{DIGEST_STATUS_COMPLETED_HEADER}\n\n"
            f"{body}\n\n"
            f"{DIGEST_STATUS_COMPLETED_LINE}"
        )

    # cancelled / expired / rejected / прочее снятое
    return f"{DIGEST_STATUS_REMOVED_HEADER}\n\n{body}"


def pinned_board_intro_html(*, board_url: str = "") -> str:
    url = (board_url or "").strip()
    if url:
        board_link = f'<a href="{escape(url)}">{DIGEST_LINK_BOARD}</a>'
    else:
        board_link = escape(DIGEST_RESPOND_HINT.replace(" → Откликнуться и помочь", ""))
    return PINNED_BOARD_INTRO_HTML.format(board_link=board_link)


def pending_exists_html(wish: Dict[str, Any]) -> str:
    """T4: уже есть просьба на модерации."""
    created = wish.get("created_at")
    if isinstance(created, datetime):
        date_s = created.strftime("%d.%m.%Y")
    else:
        date_s = str(created or "недавно")
    return PENDING_EXISTS_HTML.format(date=escape(date_s))


def donor_remind_html(wish: Dict[str, Any]) -> str:
    """T7: напоминание дарителю."""
    return DONOR_REMIND_HTML.format(title=escape(wish_button_label(wish)))


def donor_timeout_returned_html(wish: Dict[str, Any]) -> str:
    """T8: просьба вернулась в пул после таймаута (дарителю)."""
    return DONOR_TIMEOUT_RETURNED_HTML.format(title=escape(wish_button_label(wish)))


def donor_cancelled_by_requester_html(wish: Dict[str, Any]) -> str:
    """T9: проситель отменил взятую просьбу (дарителю)."""
    return DONOR_CANCELLED_BY_REQUESTER_HTML.format(
        title=escape(wish_button_label(wish))
    )


def adm_moderation_remind_html(wish_id: int) -> str:
    return ADM_MODERATION_REMIND_HTML.format(wish_id=int(wish_id))


def adm_moderation_overdue_html(wish_id: int) -> str:
    return ADM_MODERATION_OVERDUE_HTML.format(wish_id=int(wish_id))


def generosity_leaderboard_html(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return GENEROSITY_EMPTY_HTML
    lines = [GENEROSITY_TITLE_HTML, "", "<b>Топ дарителей:</b>"]
    for i, row in enumerate(rows, start=1):
        lines.append(f"{i}. {escape(generosity_line(row))}")
    return "\n".join(lines)


def wish_button_label(wish: Dict[str, Any]) -> str:
    """Подпись для inline-кнопки (без технического номера)."""
    title = (wish.get("button_title") or "").strip()
    if title:
        return title[:48]
    desc = re.sub(r"\s+", " ", str(wish.get("description") or "").strip())
    if desc:
        snippet = desc[:45]
        if len(desc) > 45:
            snippet += "…"
        return snippet
    gtype = GIFT_TYPE_LABELS.get(wish.get("gift_type") or "", "Просьба")
    return str(gtype)[:48]


def _requester_line(
    wish: Dict[str, Any],
    *,
    requester: Optional[Dict[str, Any]] = None,
    for_admin: bool = False,
) -> str:
    if for_admin:
        if not wish.get("is_anonymous"):
            if requester:
                return (
                    f"{CARD_LABEL_REQUESTER}: {escape(display_name(requester))} "
                    f"(<code>{requester.get('user_id')}</code>)"
                )
            return (
                f"{CARD_LABEL_REQUESTER}: <code>{wish.get('requester_user_id')}</code>"
            )
        return (
            f"{CARD_LABEL_REQUESTER}: {CARD_LABEL_REQUESTER_ANON} "
            f"(<code>{wish.get('requester_user_id')}</code>)"
        )
    if not wish.get("is_anonymous"):
        if requester:
            return f"<b>{CARD_LABEL_REQUESTER}:</b> {escape(display_name(requester))}"
        return f"<b>{CARD_LABEL_REQUESTER}:</b> участник клуба"
    return f"<b>{CARD_LABEL_REQUESTER}:</b> {CARD_LABEL_REQUESTER_ANON}"


def format_wish_card(
    wish: Dict[str, Any],
    *,
    requester: Optional[Dict[str, Any]] = None,
    viewer_user_id: Optional[int] = None,
    for_admin: bool = False,
) -> str:
    wid = int(wish["id"])
    gtype = GIFT_TYPE_LABELS.get(wish.get("gift_type") or "", wish.get("gift_type"))
    desc = sanitize_telegram_html(str(wish.get("description") or ""))

    if for_admin:
        status = STATUS_LABELS.get(wish.get("status") or "", wish.get("status"))
        lines = [
            f"<b>{CARD_TITLE.format(id=wid)}</b>",
            f"{CARD_LABEL_TYPE}: {escape(str(gtype))}",
            f"Статус: {escape(str(status))}",
            _requester_line(wish, requester=requester, for_admin=True),
        ]
        if wish.get("button_title"):
            lines.append(f"Кнопка: {escape(str(wish['button_title']))}")
        if wish.get("donor_user_id"):
            lines.append(f"Даритель: <code>{wish['donor_user_id']}</code>")
        if wish.get("status") in ("open", "pending_moderation"):
            exp = wish.get("expires_at")
            if isinstance(exp, datetime):
                lines.append(
                    f"{CARD_LABEL_LIST_UNTIL}: {exp.strftime('%d.%m.%Y')} "
                    f"(потом снимется из списка)"
                )
        lines.extend(["", f"<blockquote>{desc}</blockquote>"])
        return "\n".join(lines)

    lines = [
        f"<b>{CARD_VIEWER_HEADING}</b>",
        f"<b>{CARD_LABEL_TYPE}:</b> {escape(str(gtype))}",
        _requester_line(wish, requester=requester, for_admin=False),
        "",
        f"<blockquote>{desc}</blockquote>",
    ]
    return "\n".join(lines)


def digest_header_html(count: int, *, board_url: str = "") -> str:
    base = DIGEST_HEADER_HTML.format(count=count)
    url = (board_url or "").strip()
    if url:
        base += f'\n\n<a href="{escape(url)}">{DIGEST_LINK_BOARD}</a>'
    return base


def digest_item_html(wish: Dict[str, Any], *, respond_url: str = "") -> str:
    gtype = GIFT_TYPE_LABELS.get(wish.get("gift_type") or "", wish.get("gift_type"))
    label = wish_button_label(wish)
    desc = sanitize_telegram_html(str(wish.get("description") or ""))
    if len(desc) > 400:
        desc = desc[:397] + "…"
    anon = (
        CARD_LABEL_REQUESTER_ANON
        if wish.get("is_anonymous")
        else "от имени участника"
    )
    url = (respond_url or "").strip()
    if url:
        respond_line = f'<a href="{escape(url)}">{escape(DIGEST_LINK_RESPOND)}</a>'
    else:
        respond_line = f"Откликнуться: {escape(DIGEST_RESPOND_HINT)}"
    return (
        f"<b>{escape(label)}</b>\n"
        f"<i>{escape(str(gtype))} · {escape(anon)}</i>\n"
        f"<blockquote>{desc}</blockquote>\n"
        f"{respond_line}"
    )


def admin_event_html(
    event: str,
    wish: Dict[str, Any],
    *,
    extra: str = "",
) -> str:
    wid = int(wish["id"])
    base = f"<b>Доска #{wid}</b> — {escape(event)}"
    if extra:
        base += f"\n{sanitize_telegram_html(extra)}"
    return base


# ── Прозрачность состояний (по аудиту docs/wish_board_audit.md) ──────────────

def err_donor_busy_html(wish: dict, *, taken_days: int = 0) -> str:
    """Какая именно просьба блокирует — с названием и сроком.

    Прежний текст («у вас уже есть просьба в работе, сначала завершите её»)
    не называл просьбу и не давал на неё ссылку. Через несколько дней человек
    её уже не помнил — отсюда обращения «пишет, что просьба есть, а я её
    не вижу».
    """
    title = escape(str(wish.get("button_title") or "")[:80])
    when = ""
    if taken_days > 0:
        when = f" — вы взяли её {taken_days} дн. назад"
    return (
        "❌ У вас уже есть просьба в работе.\n\n"
        f"<b>№{int(wish.get('id') or 0)}</b> · «{title}»{when}\n\n"
        "Откройте её кнопкой ниже: там можно довести дело до конца "
        "или отказаться, чтобы просьба вернулась в общую ленту."
    )


BTN_OPEN_BLOCKING = "Открыть мою просьбу"

#: Просителю: даритель отказался. Раньше об этом узнавали только админы.
NOTIFY_DONOR_RELEASED_HTML = (
    "Ваша просьба снова открыта.\n\n"
    "Тот, кто взялся помочь, не смог довести дело до конца — так бывает. "
    "Просьба вернулась в общую ленту, её увидят другие участники."
)

#: Просителю: никто не откликнулся и срок вышел.
NOTIFY_WISH_EXPIRED_HTML = (
    "Срок вашей просьбы истёк.\n\n"
    "В этот раз никто не успел откликнуться. Если нужда осталась — "
    "создайте просьбу заново через /menu → «💫 Доска добрых дел», "
    "мы поднимем её в ленте."
)

#: Обеим сторонам: просьбу закрыли автоматически.
NOTIFY_AUTOCONFIRMED_REQUESTER_HTML = (
    "Ваша просьба закрыта.\n\n"
    "Помощь была отмечена выполненной, и подтверждения мы не дождались — "
    "закрыли сами, чтобы дело не висело. Если что-то пошло не так, "
    "напишите нам через /support."
)
NOTIFY_AUTOCONFIRMED_DONOR_HTML = (
    "Спасибо! Ваше доброе дело закрыто.\n\n"
    "Проситель не подтвердил его вовремя, поэтому мы закрыли просьбу сами. "
    "Теперь вы снова можете взять новую."
)


def wish_taken_before_hint(count: int) -> str:
    """Подсказка в карточке: просьбу уже брали и бросали."""
    if count < 2:
        return ""
    return (
        f"\n\n<i>Эту просьбу уже брали {count} раз(а) — "
        f"и до конца пока не довели. Если возьмётесь, пожалуйста, "
        f"доведите или сразу откажитесь.</i>"
    )


BTN_BUY_GIFT_CODE = "🎁 Купить подарочный код"
BTN_PAY_FOR_WISH = "Оплатить за просителя"
BTN_PAY_FOR_SELF = "Нет, продлить себе"


def confirm_self_payment_html(wish: Dict[str, Any]) -> str:
    """Развилка: человек взял просьбу, а оплачивает обычный тариф.

    Без этого вопроса деньги молча уходили на его собственную лицензию, а
    просьба оставалась висеть взятой. Экран оплаты выглядел одинаково в обоих
    случаях и получателя не называл.
    """
    title = escape(str(wish.get("button_title") or "")[:80])
    return (
        "⚠️ Уточним, кому идёт оплата.\n\n"
        f"Вы взялись помочь с просьбой <b>№{int(wish.get('id') or 0)}</b> — "
        f"«{title}», и она ещё не закрыта.\n\n"
        "Сейчас оформляется обычное продление — <b>оно зачтётся вам</b>, "
        "а не просителю. Если вы хотели помочь, выберите первую кнопку."
    )


# ── Отсрочка исключения из группы, пока по человеку есть живая просьба ───────

def kick_hold_donor_html(wish: Dict[str, Any], *, days_left: int) -> str:
    """Дарителю в день, когда просителя должны были исключить.

    Раньше бот просто выставлял человека за дверь, хотя помощь ему уже
    пообещали: так случилось с просьбой №58 — даритель держал её три дня,
    и просителя кикнули, пока он ждал.
    """
    title = escape(str(wish.get("button_title") or "")[:80])
    tail = (
        f"Мы подождём ещё {days_left} дн."
        if days_left > 0
        else "Это последний день отсрочки."
    )
    return (
        "Небольшая просьба.\n\n"
        f"У человека, которому вы вызвались помочь (просьба "
        f"<b>№{int(wish.get('id') or 0)}</b> — «{title}»), сегодня "
        f"закончился доступ. Обычно в этот день мы закрываем вход в группу, "
        f"но вы держите его просьбу — поэтому пока не стали.\n\n"
        f"{tail} Если получится помочь — отлично. Если планы изменились, "
        f"просто верните просьбу в общую ленту: её сразу увидят другие, "
        f"и человек не останется ни с чем.\n\n"
        "Открыть просьбу: /menu → «💫 Доска добрых дел» → «Мои добрые дела»"
    )


def kick_hold_requester_html(*, taken: bool) -> str:
    """Просителю: доступ продлён, потому что по нему есть живая просьба."""
    if taken:
        middle = (
            "Ваша просьба на Доске добрых дел уже у человека, который "
            "вызвался помочь, поэтому мы оставили вам доступ в группу."
        )
    else:
        middle = (
            "Ваша просьба на Доске добрых дел ещё открыта, поэтому мы "
            "оставили вам доступ в группу — пусть будет время её увидеть."
        )
    return (
        "Ваш доступ в клуб закончился, но вы остаётесь с нами.\n\n"
        f"{middle}\n\n"
        "Если захотите оформить участие сами — /payment. "
        "Если ситуация изменилась и помощь больше не нужна, напишите нам, "
        "и мы снимем просьбу."
    )


def donor_final_remind_html(wish: Dict[str, Any], *, hours_left: int) -> str:
    """Предупреждение дарителю перед возвратом просьбы в ленту.

    Напоминание было одно и уходило вскоре после отклика. При недельном
    сроке человек успевал забыть: 26 откликов из 44 кончились молчаливым
    таймаутом, а просьбы стояли замороженными 90% своей жизни.
    """
    title = escape(wish_button_label(wish))
    when = (
        f"через {hours_left} ч"
        if hours_left and hours_left > 0
        else "совсем скоро"
    )
    return (
        "Напоминаем про доброе дело.\n\n"
        f"Просьба «{title}» у вас, и {when} она вернётся в общую ленту — "
        "чтобы её увидели другие участники.\n\n"
        "Если уже помогли — нажмите «Готово». Если не получается, нажмите "
        "«Вернуть в список»: так человек быстрее дождётся помощи, и это "
        "совершенно нормально.\n\n"
        "Ничего не нажимать тоже можно — просьба вернётся сама."
    )


# ── Просьба подарить участие третьему лицу ───────────────────────────────────
#
# Такие просьбы заводятся с gift_type='other' («подарите участие моей подруге»),
# и у дарителя для них нет кнопки «Подарить продление»: она работает только
# когда получатель — сам проситель. Даритель брал просьбу, не находил, что
# нажать, и отказывался. На просьбе №57 так сменилось пять человек, на №60 —
# трое, причём двое отказывались и брали снова в ту же минуту.
#
# Подарить третьему лицу всё-таки можно — подарочным кодом. Инструкция ниже
# показывается дарителю прямо в карточке.

#: Слова, по которым узнаём просьбу «подарите участие другому человеку».
_THIRD_PARTY_GIFT_WORDS = (
    "подруг", "сестр", "брат", "друг", "маме", "маму", "мама",
    "знакомо", "близк", "для неё", "для нее", "для него", "ей ", "ему ",
)
_GIFT_SUBJECT_WORDS = ("участ", "подписк", "клуб", "продл", "оплат", "месяц")


def looks_like_third_party_gift(wish: Dict[str, Any]) -> bool:
    """Просьба про подарок участия НЕ самому просителю."""
    if str(wish.get("gift_type") or "") == "subscription":
        return False
    text = " ".join(
        str(wish.get(k) or "") for k in ("button_title", "description")
    ).casefold()
    if not text.strip():
        return False
    return any(w in text for w in _THIRD_PARTY_GIFT_WORDS) and any(
        w in text for w in _GIFT_SUBJECT_WORDS
    )


THIRD_PARTY_GIFT_HOWTO_HTML = (
    "\n\n<b>Как исполнить такую просьбу</b>\n"
    "Здесь участие просят не для себя, а для другого человека — поэтому "
    "обычная кнопка «Подарить продление» не подойдёт: бот не знает, кому "
    "именно дарить. Нужен подарочный код.\n\n"
    "1. Нажмите «🎁 Купить подарочный код» под этим сообщением, выберите "
    "срок и оплатите — бот пришлёт вам подарочную ссылку.\n"
    "2. Вернитесь сюда и нажмите «💬 Уточнить детали» — отправьте ссылку "
    "просителю. Он передаст её тому, для кого просил.\n"
    "3. Когда ссылку передали, нажмите «✅ Помощь оказана».\n\n"
    "<i>Ссылка одноразовая: кто первым её откроет, тот и получит участие. "
    "Поэтому отправляйте её только просителю.</i>"
)
