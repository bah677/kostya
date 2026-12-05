"""Regressions from the November member-agent audit; no network calls."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

from bot.services.member_outreach_context import (
    format_dated_history, outreach_profile_addon, repeats_recent_message,
)
from bot.services.club_scripture_pulse import (
    extract_scripture_refs, is_duplicate_pulse_quote, normalize_scripture_ref,
    resolve_pulse_since,
)
from openai_client.member_agent_verifier import schedule_clock_conflict, verify_member_agent_draft
from bot.utils.telegram_html import telegram_html_validation_error
from tests.conftest import patch_frozen_config

MSK = ZoneInfo("Europe/Moscow")
NOW = datetime(2026, 11, 19, 18, 0, tzinfo=MSK)


def response(content, finish="stop"):
    return SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content=content), finish_reason=finish,
    )], usage=None)


def test_july_goal_is_not_a_fresh_november_request():
    profile = {"stated_goals": "нужна молитва за семью", "topics_json": ["про отношения"],
               "last_dm_at": datetime(2026, 7, 3, tzinfo=MSK)}
    text = outreach_profile_addon(profile, now=NOW)
    assert "нужна молитва за семью" not in text
    assert "про отношения" not in text
    assert profile["stated_goals"] == "нужна молитва за семью"


def test_recent_personal_goal_is_kept():
    assert "молитва за семью" in outreach_profile_addon({
        "last_dm_at": NOW, "stated_goals": "молитва за семью",
    }, now=NOW)


def test_dated_history_separates_user_from_bot_and_drops_old_and_undated():
    messages = [
        {"role": "user", "content": "июльская просьба", "created_at": NOW - timedelta(days=120)},
        {"role": "user", "content": "старые слова без даты"},
        {"role": "user", "content": "новая просьба", "created_at": NOW},
        {"role": "assistant", "content": "бот снова придумал просьбу", "created_at": NOW},
    ]
    text = format_dated_history(messages, now=NOW, users_only=True)
    assert "19.11.2026" in text and "новая просьба" in text
    assert "июльская" not in text and "без даты" not in text and "придумал" not in text
    assert "только для проверки повторов" in format_dated_history(messages, now=NOW)


@pytest.mark.parametrize("old,new", [
    ("Иакова 5:16", "Иак. 5:16"),
    ("К Галатам 6:2", "Гал. 6:2"),
    ("1-е Фессалоникийцам 5:18", "1 Фес. 5:18"),
    ("1 Петра 5:7", "1 Пет. 5:7"),
])
def test_scripture_abbreviations_deduplicate(old, new):
    assert normalize_scripture_ref(old) == normalize_scripture_ref(new)
    assert is_duplicate_pulse_quote(f"<blockquote>Цитата <i>({new})</i></blockquote>", [old])


def test_new_digest_must_not_recycle_yesterdays_scripture():
    history = [{"role": "assistant", "content": "Молитесь друг за друга (Иакова 5:16)"}]
    assert repeats_recent_message("Совсем другая подводка. Молитесь друг за друга (Иак. 5:16)", history)
    assert not repeats_recent_message("Другая тема и другой стих (Рим. 12:2)", history)


def test_near_duplicate_and_user_quotation_are_distinguished():
    old = "Хочу рассказать о молитве за семью и отношения. " * 4
    assert repeats_recent_message(old + "Напиши мне.", [{"role": "assistant", "content": old}])
    assert not repeats_recent_message(old, [{"role": "user", "content": old}])


def test_stalled_pulse_cannot_read_weeks_of_old_news():
    since = resolve_pulse_since(last_run=NOW - timedelta(days=20), now_msk=NOW,
                               slot_hour=12, pulse_hours=(12, 21))
    assert since == NOW - timedelta(hours=36)
    recent = NOW - timedelta(hours=5)
    assert resolve_pulse_since(last_run=recent, now_msk=NOW,
                              slot_hour=12, pulse_hours=(12, 21)) == recent


@pytest.mark.parametrize("reference", ["Мф. 18:19", "Матфея 18:20", "Иоанна 8:36", "Псалом 138:14"])
def test_prayer_verse_is_not_an_event_clock(reference):
    context = "=== РАСПИСАНИЕ КЛУБА ===\n20.11 12:00 — эфир\n=== КОНЕЦ РАСПИСАНИЯ ==="
    assert extract_scripture_refs(reference)
    assert schedule_clock_conflict(f"Вот молитва согласия. ({reference})", context) is None
    assert schedule_clock_conflict(f"Молитва. ({reference}) Эфир в 19:00", context) is not None


@pytest.mark.parametrize("text", ["<b>оборванный текст", "<b><i>ошибка</b></i>", '<a>без адреса</a>'])
def test_bad_html_is_blocked_before_telegram(text):
    assert telegram_html_validation_error(text)


def test_balanced_html_is_valid():
    assert telegram_html_validation_error('<b>Молитва</b>\n<blockquote>Текст <i>(Мф. 18:19)</i></blockquote>') is None


@pytest.mark.asyncio
async def test_verifier_does_not_spend_its_answer_budget_on_thinking():
    client = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=response('{"ok":true,"issues":[],"severity":"none"}'))
    result = await verify_member_agent_draft(client, draft="Вот текст молитвы.", user_message="Напиши молитву",
        verification_context="", allowed_links=[], user_id=1)
    assert result.ok
    assert client.chat.completions.create.call_args.kwargs["extra_body"] == {"thinking": {"type": "disabled"}}


@pytest.mark.asyncio
@pytest.mark.parametrize("raw,finish", [('{"ok":"false"}', "stop"), ('{"ok":true}', "length")])
async def test_bad_verifier_output_never_approves(raw, finish):
    client = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=response(raw, finish))
    result = await verify_member_agent_draft(client, draft="Ответ", user_message="Вопрос",
        verification_context="", allowed_links=[], user_id=1)
    assert not result.ok


def policy_storage():
    store = AsyncMock()
    store.is_telegram_admin_id.return_value = False
    store.user_has_active_license.return_value = True
    store.get_user.return_value = {"is_active": True}
    store.get_outreach_state.return_value = {}
    store.get_proactive_sent_count_today.return_value = 0
    store.user_got_air_invite_today.return_value = False
    store.get_club_first_week.return_value = None
    store.get_member_outreach_history.return_value = []
    store.get_member_outreach_activity.return_value = {"unanswered": 0, "last_sent_at": None}
    store.get_member_profile.return_value = {}
    return store


@pytest.mark.asyncio
@pytest.mark.parametrize("case,expected", [
    ("admin", "admin_no_unsolicited_dm"), ("blocked", "unreachable_user"),
    ("silent", "two_unanswered_in_14d"), ("recent", "editorial_cooldown_48h"),
    ("refusal", "explicit_refusal"), ("sensitive", "sensitive_context"),
])
async def test_outreach_hard_guards_run_before_llm(case, expected, monkeypatch):
    from bot.services import club_engagement_policy as mod
    patch_frozen_config(monkeypatch, mod, CLUB_OUTREACH_DM_PILOT_ONLY=False)
    store = policy_storage()
    if case == "admin": store.is_telegram_admin_id.return_value = True
    if case == "blocked": store.get_user.return_value = {"bot_blocked_at": NOW}
    if case == "silent": store.get_member_outreach_activity.return_value = {"unanswered": 2}
    if case == "recent": store.get_member_outreach_activity.return_value = {"last_sent_at": datetime.now(MSK)}
    if case in ("refusal", "sensitive"):
        store.get_member_outreach_history.return_value = [{"role": "user", "created_at": NOW,
            "content": "Не пишите мне" if case == "refusal" else "у меня умер близкий"}]
    llm = AsyncMock()
    monkeypatch.setattr(mod, "logged_deepseek_chat", llm)
    decision = await mod.decide_club_outreach(store, 1, kind="digest", api_key="fake")
    assert not decision.allow and decision.reason == expected
    llm.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [None, "not json", '{"allow":"false"}', '{"allow":false}'])
async def test_editorial_policy_never_allows_on_failure(raw, monkeypatch):
    from bot.services import club_engagement_policy as mod
    patch_frozen_config(monkeypatch, mod, CLUB_OUTREACH_DM_PILOT_ONLY=False)
    monkeypatch.setattr(mod, "logged_deepseek_chat", AsyncMock(return_value=(raw, None)))
    result = await mod.decide_club_outreach(policy_storage(), 1, kind="digest", api_key="fake")
    assert not result.allow


@pytest.mark.asyncio
async def test_first_week_anchor_reaches_verifier_allowlist(monkeypatch):
    from bot.services import member_proactive_service as mod
    patch_frozen_config(monkeypatch, mod, MEMBER_AGENT_VERIFIER_ENABLED=True)
    store = policy_storage()
    anchor = "https://t.me/c/3882558802/30776"
    runner = AsyncMock(return_value=f'<a href="{anchor}">К разговору</a>')
    monkeypatch.setattr(mod, "run_with_verifier_retries", runner)
    monkeypatch.setattr(mod, "fetch_schedule_allowed_links", AsyncMock(return_value=[]))
    await mod.compose_proactive_message(user_storage=store, llm_client=MagicMock(), rag_stack=None,
        user_id=1, plan={"goal": "first_week", "composer_hint": f"Открой {anchor}"},
        schedule_addon="", profile={}, trusted_links=[anchor])
    assert anchor in runner.call_args.kwargs["verify_kwargs"]["allowed_links"]


@pytest.mark.asyncio
async def test_digest_rejects_repeated_scripture_instead_of_sending_it(monkeypatch):
    from bot.services import club_digest_dm_personalize as mod
    store = policy_storage()
    store.get_member_outreach_history.return_value = [{
        "role": "assistant", "content": "Вчера молились (Иакова 5:16)", "created_at": NOW,
    }]
    monkeypatch.setattr(mod, "logged_deepseek_chat", AsyncMock(return_value=(
        "Новый день, а вот прежний стих (Иак. 5:16)", {},
    )))
    assert await mod.personalize_digest_for_user(store, user_id=1, base_digest_html="Новые разговоры",
                                                  api_key="fake") is None


def test_dm_scripture_commit_keeps_group_state_untouched(tmp_path, monkeypatch):
    from bot.services import club_scripture_pulse as pulse
    from bot.services.club_scripture_dm import ScriptureBatchResult, commit_scripture_batch, dm_scripture_state_path
    group = tmp_path / "club_scripture_pulse_state.json"
    group.write_text('{"recent_refs":["Галатам 6:2"]}')
    monkeypatch.setattr(pulse, "_STATE_FILE", group)
    commit_scripture_batch(ScriptureBatchResult("Свежая тема", '<blockquote>Текст <i>(Иакова 5:16)</i></blockquote>', 5, False))
    assert json.loads(group.read_text()) == {"recent_refs": ["Галатам 6:2"]}
    assert json.loads(dm_scripture_state_path().read_text())["recent_refs"] == ["Иакова 5:16"]


@pytest.mark.asyncio
async def test_scripture_base_uses_complete_output_without_thinking(monkeypatch):
    from bot.services import club_scripture_dm as mod
    patch_frozen_config(monkeypatch, mod, CLUB_SCRIPTURE_PULSE_MIN_MESSAGES=1)
    monkeypatch.setattr(mod, "fetch_club_group_messages_since", AsyncMock(return_value=[
        {"user_id": 1, "first_name": "Участник", "created_at": NOW, "content": "Благодарю за поддержку"},
    ]))
    monkeypatch.setattr(mod, "load_last_pulse_at", lambda *args: NOW)
    monkeypatch.setattr(mod, "load_recent_pulse_quote_refs", lambda *args: [])
    monkeypatch.setattr(mod, "load_recent_pulse_plain_texts", lambda *args: [])
    raw = json.dumps({"rationale": "О поддержке", "quote_html": "<blockquote>Текст <i>(Галатам 6:2)</i></blockquote>"})
    llm = AsyncMock(return_value=(raw, {"finish_reason": "stop"}))
    monkeypatch.setattr(mod, "logged_deepseek_chat", llm)
    batch = await mod.build_scripture_batch(None, None, club_group_id=-1003882558802, api_key="fake", slot_hour=12)
    assert not batch.skipped and batch.message_count == 1
    assert llm.call_args.kwargs["thinking"] == "disabled"
    llm.return_value = (raw, {"finish_reason": "length"})
    batch = await mod.build_scripture_batch(None, None, club_group_id=-1003882558802, api_key="fake", slot_hour=12)
    assert batch.skipped
