"""Журнал дополнительных оплачиваемых операций на общем хосте сервисов."""
import logging
import os
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

log = logging.getLogger(__name__)


def journal_path():
    return Path(os.getenv("AI_COST_JOURNAL") or Path.home() / ".local/state/kostya/ai_cost.sqlite3")


def record(source, provider, model, kind, *, request_id=None, prompt=0, completion=0,
           cached=0, credits=None, estimate_usd=None, unresolved=False, at=None, count=1, duration=None, db_fallback=False):
    """Идентификатор ответа защищает от повторного учёта при повторной обработке."""
    try:
        if not source:
            raise ValueError("missing billing source")
        path = journal_path()
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=3)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                source TEXT, provider TEXT, request_id TEXT, model TEXT, request_kind TEXT,
                at REAL, prompt_tokens INTEGER, completion_tokens INTEGER, cached_input_tokens INTEGER,
                credits REAL, estimate_usd REAL, unresolved INTEGER, request_count INTEGER,
                duration_sec REAL, db_fallback INTEGER,
                PRIMARY KEY (source,provider,request_id))""")
            db.execute("CREATE INDEX IF NOT EXISTS events_day ON events(source,at)")
            db.execute("""INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                          ON CONFLICT(source,provider,request_id) DO UPDATE SET
                            model=excluded.model, request_kind=excluded.request_kind,
                            at=excluded.at, prompt_tokens=excluded.prompt_tokens,
                            completion_tokens=excluded.completion_tokens,
                            cached_input_tokens=excluded.cached_input_tokens,
                            credits=excluded.credits, estimate_usd=excluded.estimate_usd,
                            unresolved=0, duration_sec=excluded.duration_sec
                          WHERE events.unresolved=1 AND excluded.unresolved=0""",
                       (source, provider, request_id or str(uuid.uuid4()), model, kind,
                        time.time() if at is None else at, prompt, completion, cached,
                        credits, estimate_usd, int(unresolved), count, duration, int(db_fallback)))
        return True
    except Exception:
        log.exception("Ошибка записи расхода %s/%s/%s", source, provider, kind)
        return False


def record_response(response, model, kind, *, provider=None):
    usage = getattr(response, "usage", None)
    model = getattr(response, "model", None) or model
    provider = provider or ("deepseek" if model.startswith("deepseek") else "openai")
    details = getattr(usage, "prompt_tokens_details", None)
    return record(os.getenv("DB_NAME"), provider, model, kind,
                  request_id=getattr(response, "_request_id", None) or getattr(response, "id", None),
                  prompt=getattr(usage, "prompt_tokens", 0) or 0,
                  completion=getattr(usage, "completion_tokens", 0) or 0,
                  cached=getattr(usage, "prompt_cache_hit_tokens", 0) or getattr(details, "cached_tokens", 0) or 0,
                  unresolved=not (getattr(usage, "total_tokens", None) or getattr(usage, "prompt_tokens", None)
                                  or getattr(usage, "completion_tokens", None)))


def record_speech(provider, model, chars, headers):
    return record(os.getenv("BIBLIA_DB_NAME") or os.getenv("DB_NAME"), provider, model, "prayer_speech",
                  request_id=headers.get("request-id") or headers.get("x-request-id"),
                  prompt=chars, credits=headers.get("character-cost"),
                  unresolved=provider != "elevenlabs")


def read_events(source, start, end):
    path = journal_path()
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(
            "SELECT * FROM events WHERE source=? AND at>=? AND at<?",
            (source, start.timestamp(), end.timestamp()))]

def meter_embeddings(function, model_name):
    create = function.client.embeddings.create

    def metered_create(**kwargs):
        response = create(**kwargs)
        record_response(response, model_name, "embedding", provider="openai")
        return response

    function.client.embeddings.create = metered_create
    return function
