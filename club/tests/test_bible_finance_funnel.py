"""Воронка плана чтения о финансах: метки, два вопроса, приглашение в клуб."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import pytest

from tests.conftest import patch_frozen_config

from bot.features import bible_finance as bf_mod
from bot.features.bible_finance import BibleFinanceFeature, build_finplan_deeplink
from bot.services.attribution_touch import parse_start_payload
from bot.states import BibleFinanceStates
from bot.texts import ru_bible_finance as txt


# --------------------------------------------------------------------- дублёры


@dataclass
class FakeStorage:
    active: Dict[int, Optional[dict]] = field(default_factory=dict)
    goals: Dict[int, List[str]] = field(default_factory=dict)
    events: List[Dict[str, Any]] = field(default_factory=list)
    activity: Dict[int, bool] = field(default_factory=dict)
    promos: List[tuple] = field(default_factory=list)

    async def get_user_active_license(self, user_id: int):
        return self.active.get(user_id)

    async def user_had_activity_since(self, user_id: int, since) -> bool:
        return bool(self.activity.get(user_id))

    async def append_member_stated_goals_fragment(
        self, user_id: int, fragment: str, *, source: str = "llm_extract"
    ) -> bool:
        self.goals.setdefault(user_id, []).append(f"{source}:{fragment}")
        return True

    async def assign_user_promo_campaign(self, user_id: int, guid: str) -> bool:
        self.promos.append((user_id, guid))
        return True

    async def log_interaction(self, **kwargs) -> None:
        self.events.append(kwargs)


class FakeState:
    def __init__(self, state=None):
        self._state = state
        self._data: Dict[str, Any] = {}

    async def get_state(self):
        return self._state

    async def set_state(self, value):
        self._state = value.state if hasattr(value, "state") else value

    async def get_data(self):
        return dict(self._data)

    async def update_data(self, **kwargs):
        self._data.update(kwargs)


class FakeBot:
    def __init__(self):
        self.messages: List[dict] = []

    async def send_message(self, chat_id, text, **kwargs):
        self.messages.append({"chat_id": chat_id, "text": text, **kwargs})


class FakeMessage:
    def __init__(self, bot: FakeBot, user_id: int = 7):
        self.bot = bot
        self.chat = type("C", (), {"id": user_id})()
        self.from_user = type("U", (), {"id": user_id, "is_bot": False})()
        self.answers: List[dict] = []

    async def answer(self, text, **kwargs):
        self.answers.append({"text": text, **kwargs})


def _feature(storage) -> BibleFinanceFeature:
    return BibleFinanceFeature(user_storage=storage, feature_manager=None)


def _events(storage, event_type: str) -> List[dict]:
    return [e for e in storage.events if e.get("event_type") == event_type]


# ------------------------------------------------------------- ФИН-2: метки


def test_two_separate_marks():
    """Клубная ссылка и ссылка из профиля ложатся разными ключами."""
    assert build_finplan_deeplink("Talk_God_Bot") == (
        "https://t.me/Talk_God_Bot?start=finplan"
    )
    assert build_finplan_deeplink("Talk_God_Bot", source="ig") == (
        "https://t.me/Talk_God_Bot?start=finplan_ig"
    )


def test_club_mark_unchanged_by_default():
    """Пост в клубной группе собирается без source — ключ не должен поехать."""
    assert build_finplan_deeplink("@Talk_God_Bot").endswith("start=finplan")


def test_instagram_mark_is_marketing_touch():
    touch = parse_start_payload("finplan_ig")
    assert touch is not None
    assert touch.touch_key == "finplan_ig"
    assert touch.touch_kind == "start_payload"


def test_both_params_open_the_plan():
    f = _feature(FakeStorage())
    assert f._matched_source("finplan") == "finplan"
    assert f._matched_source("finplan_ig") == "finplan_ig"
    assert f._matched_source("FINPLAN_IG") == "finplan_ig"
    assert f._matched_source("finplan_other") is None
    assert f._matched_source("") is None


# ------------------------------------------------------- ФИН-4: два вопроса


@pytest.mark.asyncio
async def test_first_answer_leads_to_second_question():
    storage = FakeStorage()
    f = _feature(storage)
    state = FakeState(BibleFinanceStates.waiting_q1.state)
    msg = FakeMessage(FakeBot())

    await f.handle_message(msg, state, "долги по двум картам, нечем закрывать")

    assert await state.get_state() == BibleFinanceStates.waiting_q2.state
    assert msg.answers[0]["text"] == txt.QUESTION_2_HTML


@pytest.mark.asyncio
async def test_answers_saved_in_own_words():
    """Ответ ложится в stated_goals как есть — ценность в формулировке."""
    storage = FakeStorage()
    f = _feature(storage)
    msg = FakeMessage(FakeBot())

    await f.handle_message(
        msg, FakeState(BibleFinanceStates.waiting_q1.state), "страшно открывать счёт"
    )
    assert storage.goals[7] == ["finplan_q1:страшно открывать счёт"]

    await f.handle_message(
        msg, FakeState(BibleFinanceStates.waiting_q2.state), "пробовал копить, срывался"
    )
    assert "finplan_q2:пробовал копить, срывался" in storage.goals[7]


@pytest.mark.asyncio
async def test_too_short_answer_not_saved():
    storage = FakeStorage()
    f = _feature(storage)
    await f.handle_message(
        FakeMessage(FakeBot()), FakeState(BibleFinanceStates.waiting_q1.state), "ок"
    )
    assert storage.goals == {}


@pytest.mark.asyncio
async def test_question_skipped_when_person_already_talking():
    """Если человек сам заговорил — анкета не забирает его разговор."""
    storage = FakeStorage(activity={7: True})
    f = _feature(storage)
    bot = FakeBot()
    state = FakeState()
    txt_delay = txt.QUESTION_DELAY_SECONDS
    try:
        txt.QUESTION_DELAY_SECONDS = 0
        await f._ask_first_question_later(
            bot=bot,
            chat_id=7,
            user_id=7,
            state=state,
            source="finplan_ig",
            delivered_at=datetime.now(timezone.utc),
        )
    finally:
        txt.QUESTION_DELAY_SECONDS = txt_delay

    assert bot.messages == []
    assert await state.get_state() is None


# --------------------------------------------------- ФИН-3: ветки приглашения


@pytest.mark.asyncio
async def test_branch_never_paid_offers_club():
    storage = FakeStorage()
    f = _feature(storage)
    bot = FakeBot()
    await f._send_club_branch(
        bot=bot, chat_id=7, user_id=7, state=FakeState(), after="dialog"
    )
    assert bot.messages[0]["text"] == txt.CLUB_NEVER_HTML
    assert _events(storage, "club_offer_sent")[0]["data"]["branch"] == "never"


@pytest.mark.asyncio
async def test_branch_active_license_sells_nothing(monkeypatch):
    storage = FakeStorage(active={7: {"expires_at": "later"}})
    f = _feature(storage)
    bot = FakeBot()
    await f._send_club_branch(
        bot=bot, chat_id=7, user_id=7, state=FakeState(), after="dialog"
    )
    assert bot.messages[0]["text"] == txt.CLUB_ACTIVE_HTML
    assert bot.messages[0].get("reply_markup") is None  # нет feature_manager
    assert _events(storage, "club_offer_sent")[0]["data"]["branch"] == "active"


@pytest.mark.asyncio
async def test_branch_expired_gets_discount(monkeypatch):
    storage = FakeStorage()
    f = _feature(storage)
    bot = FakeBot()
    monkeypatch.setattr(bf_mod, "user_had_any_license", _always_true)
    patch_frozen_config(monkeypatch, bf_mod, FINPLAN_RETURN_PROMO_GUID="finreturn30")
    await f._send_club_branch(
        bot=bot, chat_id=7, user_id=7, state=FakeState(), after="timeout"
    )
    assert bot.messages[0]["text"] == txt.CLUB_EXPIRED_HTML
    assert storage.promos == [(7, "finreturn30")]
    assert _events(storage, "club_offer_sent")[0]["data"]["branch"] == "expired"


@pytest.mark.asyncio
async def test_expired_branch_works_without_configured_promo(monkeypatch):
    """GUID не прописан — ветка живёт, просто без скидки."""
    storage = FakeStorage()
    f = _feature(storage)
    bot = FakeBot()
    monkeypatch.setattr(bf_mod, "user_had_any_license", _always_true)
    patch_frozen_config(monkeypatch, bf_mod, FINPLAN_RETURN_PROMO_GUID="")
    await f._send_club_branch(
        bot=bot, chat_id=7, user_id=7, state=FakeState(), after="timeout"
    )
    assert bot.messages[0]["text"] == txt.CLUB_EXPIRED_HTML
    assert storage.promos == []


@pytest.mark.asyncio
async def test_club_offer_sent_only_once():
    """Подстраховка по таймауту не должна задваивать приглашение."""
    storage = FakeStorage()
    f = _feature(storage)
    bot = FakeBot()
    state = FakeState()
    await f._send_club_branch(
        bot=bot, chat_id=7, user_id=7, state=state, after="dialog"
    )
    await f._send_club_branch(
        bot=bot, chat_id=7, user_id=7, state=state, after="timeout"
    )
    assert len(bot.messages) == 1
    assert len(_events(storage, "club_offer_sent")) == 1


async def _always_true(*_args, **_kwargs) -> bool:
    return True


# ------------------------------------------------------------ ФИН-6: события


@pytest.mark.asyncio
async def test_funnel_steps_are_logged():
    storage = FakeStorage()
    f = _feature(storage)
    msg = FakeMessage(FakeBot())
    await f.handle_message(
        msg, FakeState(BibleFinanceStates.waiting_q1.state), "нет денег на жизнь"
    )
    kinds = [e["event_type"] for e in storage.events]
    assert "q1_answered" in kinds
    assert all(e["event_category"] == "bible_finance" for e in storage.events)
