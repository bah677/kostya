"""Read-only member-agent metrics. Never sends messages or changes database state.

Example (from club):
  venv/bin/python scripts/audit_member_agent.py --env /home/appuser/club/.env

Output contains aggregate counts, not private dialogue transcripts or credentials.
"""

import argparse
import asyncio
import json
from datetime import datetime, timedelta, timezone

import asyncpg
from dotenv import dotenv_values


QUERIES = {
    "private_messages": """
        SELECT role, COUNT(*) AS messages, COUNT(DISTINCT user_id) AS people
        FROM messages WHERE chat_type='private' AND deleted_at IS NULL
          AND created_at >= $1 AND created_at < $2 GROUP BY role
    """,
    "outreach": """
        SELECT e.event_type, COUNT(*) AS sent, COUNT(DISTINCT e.user_id) AS people,
          COUNT(*) FILTER (WHERE EXISTS (
            SELECT 1 FROM messages m WHERE m.user_id=e.user_id AND m.chat_type='private'
              AND m.role='user' AND m.deleted_at IS NULL
              AND COALESCE(m.message_type,'') <> 'callback'
              AND COALESCE(TRIM(m.content),'') <> '' AND m.content NOT LIKE '/%'
              AND m.created_at>e.created_at AND m.created_at<e.created_at+INTERVAL '48 hours'
              AND m.created_at<$2
          )) AS followed_by_human_dm_48h,
          COUNT(*) FILTER (WHERE EXISTS (
            SELECT 1 FROM messages m WHERE m.user_id=e.user_id AND m.chat_type IN ('group','supergroup')
              AND m.chat_id=-1003882558802 AND m.role='user' AND m.deleted_at IS NULL
              AND COALESCE(TRIM(m.content),'') <> ''
              AND m.created_at>e.created_at AND m.created_at<e.created_at+INTERVAL '48 hours'
              AND m.created_at<$2
          )) AS followed_by_club_group_message_48h
        FROM member_profile_events e WHERE e.created_at >= $1 AND e.created_at < $2
          AND e.event_type IN ('proactive_sent','club_digest_dm_sent','club_scripture_dm_sent')
        GROUP BY e.event_type
    """,
    "member_replies_inferred": """
        SELECT COUNT(*) AS replies, COUNT(DISTINCT m.user_id) AS people,
          COUNT(*) FILTER (WHERE m.content LIKE 'Сейчас не получилось собрать ответ так, как нужно.%') AS technical_fallbacks,
          COUNT(*) FILTER (WHERE m.content LIKE '%/support%') AS mentions_support,
          COUNT(*) FILTER (WHERE m.content ~* '(чат|групп)') AS mentions_group
        FROM messages m WHERE m.chat_type='private' AND m.subtype='agent_reply'
          AND m.deleted_at IS NULL AND m.created_at >= $1 AND m.created_at < $2
          AND EXISTS (SELECT 1 FROM token_usage t WHERE t.user_id=m.user_id
            AND t.request_kind='member_chat_completion'
            AND t.created_at BETWEEN m.created_at-INTERVAL '3 minutes' AND m.created_at)
    """,
    "all_fallbacks": """
        SELECT COUNT(*) AS messages, COUNT(DISTINCT user_id) AS people
        FROM messages WHERE chat_type='private' AND deleted_at IS NULL
          AND created_at >= $1 AND created_at < $2
          AND content LIKE 'Сейчас не получилось собрать ответ так, как нужно.%'
    """,
    "llm": """
        SELECT request_kind, COUNT(*) AS calls, COUNT(DISTINCT user_id) AS people,
          SUM(total_tokens) AS total_tokens,
          COUNT(*) FILTER (WHERE metadata->>'finish_reason'='length') AS explicitly_truncated,
          COUNT(*) FILTER (WHERE completion_tokens >= CASE request_kind
            WHEN 'proactive_planner' THEN 600 WHEN 'member_agent_verifier' THEN 800
            ELSE 2147483647 END) AS at_known_output_budget,
          ROUND(AVG(reasoning_output_tokens)) AS avg_reasoning_tokens
        FROM token_usage WHERE created_at >= $1 AND created_at < $2 GROUP BY request_kind
    """,
    "support": """
        SELECT status, COUNT(*) AS tickets,
          COUNT(*) FILTER (WHERE replied_at IS NOT NULL) AS replied
        FROM support_tickets WHERE created_at >= $1 AND created_at < $2 GROUP BY status
    """,
    "founder_scripture": """
        SELECT created_at, meta FROM member_profile_events
        WHERE user_id=367302291 AND event_type='club_scripture_dm_sent'
          AND created_at >= $1 AND created_at < $2 ORDER BY created_at
    """,
}


async def collect(args):
    env = dotenv_values(args.env)
    end = datetime.fromisoformat(args.as_of) if args.as_of else datetime.now(timezone.utc)
    if end.tzinfo is None:
        raise ValueError("--as-of requires a UTC offset")
    start = end - timedelta(days=args.days)
    conn = await asyncpg.connect(
        host=env["DB_HOST"], port=int(env.get("DB_PORT") or 5432), database=env["DB_NAME"],
        user=env["DB_USER"], password=env["DB_PASSWORD"],
        server_settings={"default_transaction_read_only": "on", "statement_timeout": "30000"},
    )
    try:
        async with conn.transaction(readonly=True, isolation="repeatable_read"):
            results = {"window_start": start.isoformat(), "window_end": end.isoformat(),
                "method": "Member replies inferred from same-user member completion within preceding 3 minutes; 48h response is observational, not attribution. Recent sends have incomplete follow-up."}
            for name, sql in QUERIES.items():
                results[name] = [dict(row) for row in await conn.fetch(sql, start, end)]
        print(json.dumps(results, ensure_ascii=False, default=str, indent=2))
    finally:
        await conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", required=True)
    parser.add_argument("--days", type=int, default=30, choices=range(1, 366))
    parser.add_argument("--as-of", help="ISO timestamp with UTC offset for a reproducible window")
    asyncio.run(collect(parser.parse_args()))
