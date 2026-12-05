"""Расходы общего бюджета по явному списку баз на сервере проектов."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import asyncpg
from dotenv import dotenv_values

from ai_cost_events import read_events
from bot.services.llm_cost_report import cost_report_from_rows, fetch_connection_usage_rows

log = logging.getLogger(__name__)
_MSK = ZoneInfo("Europe/Moscow")
_WORKSPACE = Path(__file__).resolve().parents[3]
_DEV = _WORKSPACE.parent
_SERVER = _DEV.parent

# Значения сверяются с current_database() до чтения расходов.
_SOURCES = (
    ("БиблияБот", "biblia_bot", _WORKSPACE / "avatar_kostya/.env"),
    ("БиблияБот", "biblia_es", _SERVER / "biblia/.env.es"),
    ("Клуб", "club_db", _WORKSPACE / "avatar_kostya/.env"),
    ("Аватар", "avatar_db_kostya", _WORKSPACE / "avatar_kostya/.env"),
    ("Агентство", "agency", _WORKSPACE / "agency/.env"),
    ("Другие аватары", "avatar_db", _DEV / "avatar/.env"),
    ("Другие аватары", "avatar_db_anna", _DEV / "avatar_anna/.env"),
    ("Другие аватары", "avatar_db_me", _DEV / "avatar_me/.env"),
)


async def _read(source, envfile, day):
    cfg = dotenv_values(envfile)
    prefix = {"agency": "AGENCY_DB_", "biblia_bot": "BIBLIA_MAIL_DB_", "club_db": "CLUB_DB_"}.get(source, "DB_")
    name = cfg.get("BIBLIA_DB_NAME") if source == "biblia_es" else cfg.get(prefix + "NAME")
    if name != source:
        raise ValueError(f"Имя базы источника {source} не совпадает с настройкой")
    start = datetime.combine(day, time.min, tzinfo=_MSK)
    end = start + timedelta(days=1)
    conn = await asyncpg.connect(host=cfg[prefix + "HOST"], port=int(cfg[prefix + "PORT"]),
                                 user=cfg[prefix + "USER"], password=cfg[prefix + "PASSWORD"],
                                 database=source, timeout=5, command_timeout=30,
                                 server_settings={"default_transaction_read_only": "on"})
    try:
        if await conn.fetchval("SELECT current_database()") != source:
            raise ValueError(f"Подключение вернуло другую базу для {source}")
        extra = read_events(source, start, end)
        if source == "agency":
            rows = [dict(r) for r in await conn.fetch("""
                SELECT provider, model, created_at AS hour, 1 AS request_count,
                    prompt_tokens, completion_tokens,
                    COALESCE((to_jsonb(llm_calls)#>>'{raw_usage,prompt_cache_hit_tokens}')::bigint,
                             (to_jsonb(llm_calls)#>>'{raw_usage,prompt_tokens_details,cached_tokens}')::bigint,0)
                             AS cached_input_tokens,
                    (to_jsonb(llm_calls)#>>'{raw_usage,cache_read_input_tokens}')::bigint AS claude_cache_read,
                    (to_jsonb(llm_calls)#>>'{raw_usage,cache_creation_input_tokens}')::bigint AS claude_cache_write,
                    CASE WHEN has_web AND ok THEN 'agency_web' ELSE 'agency_chat' END AS request_kind,
                    (COALESCE(prompt_tokens,0)+COALESCE(completion_tokens,0)=0
                      AND (ok OR COALESCE(error_text,'') !~* '(error code: |status code: |HTTP )40[0134]'))::int AS unresolved
                FROM llm_calls WHERE created_at >= $1 AND created_at < $2
                """, start, end)]
        else:
            rows = await fetch_connection_usage_rows(conn, day)
            # INSERT мог пройти, хотя клиент не получил подтверждение.
            ids = [r["request_id"] for r in extra if r["db_fallback"]]
            if ids:
                stored = {r[0] for r in await conn.fetch(
                    "SELECT request_id FROM token_usage WHERE request_id = ANY($1::text[])", ids)}
                extra = [r for r in extra if not r["db_fallback"] or r["request_id"] not in stored]
    finally:
        await conn.close()
    rows.extend(extra)
    return rows


async def project_reports(day):
    results = await asyncio.gather(*(_read(db, path, day) for _, db, path in _SOURCES),
                                   return_exceptions=True)
    by_label = {}
    for (label, db, _), result in zip(_SOURCES, results):
        if isinstance(result, Exception):
            log.error("Расходы %s недоступны (%s)", db, type(result).__name__)
            by_label[label] = None
        elif by_label.setdefault(label, []) is not None:
            by_label[label].extend(result)
    return {label: cost_report_from_rows(rows, day) if rows is not None else None
            for label, rows in by_label.items() if label != "Другие аватары" or rows != []}


async def elevenlabs_check(day, reports, key):
    """Общий ключ RU/ES и аватара. Расхождение остаётся в исходных единицах."""
    import httpx

    if not key:
        return "ElevenLabs · нет доступа к сверке"
    counted = {}
    for label in ("БиблияБот", "Аватар"):
        report = reports.get(label)
        if report is None:
            return "ElevenLabs · для сверки нужны данные обоих проектов"
        for line in report.lines:
            if line.provider == "elevenlabs":
                counted[line.model] = counted.get(line.model, 0) + line.prompt_tokens
    start = datetime.combine(day, time.min, tzinfo=_MSK)
    params = dict(start_unix=int(start.timestamp()*1000),
                  end_unix=int((start + timedelta(days=1)).timestamp()*1000)-1,
                  aggregation_interval="hour", breakdown_type="model")
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            async def metric(name):
                response = await client.get("https://api.elevenlabs.io/v1/usage/character-stats",
                                            headers={"xi-api-key": key}, params={**params, "metric": name})
                response.raise_for_status()
                return {model: int(sum(values)) for model, values in response.json()["usage"].items()
                        if any(values)}
            chars, calls = await asyncio.gather(metric("tts_characters"), metric("request_count"))
    except Exception as exc:
        log.warning("Сверка ElevenLabs недоступна (%s)", type(exc).__name__)
        return "ElevenLabs · сверка недоступна"
    local_calls = {}
    for label in ("БиблияБот", "Аватар"):
        for line in reports[label].lines:
            if line.provider == "elevenlabs":
                local_calls[line.model] = local_calls.get(line.model, 0) + line.requests
    if chars != counted or calls != local_calls:
        return (f"ElevenLabs · провайдер {sum(calls.values())} выз. / {sum(chars.values())} симв., "
                f"в учёте {sum(local_calls.values())} / {sum(counted.values())}")
    return ""
