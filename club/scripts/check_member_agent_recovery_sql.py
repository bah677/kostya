"""Exercise the member-agent queries on a disposable PostgreSQL cluster.

Run from club: venv/bin/python scripts/check_member_agent_recovery_sql.py
No production connection, environment credentials, or Telegram calls are used.
"""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import subprocess
import sys
import tempfile

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from storage.db.member_outreach import MemberOutreachMixin
from storage.db.member_profiles import MemberProfilesMixin

PG = Path("/usr/lib/postgresql/16/bin")


class Store(MemberOutreachMixin, MemberProfilesMixin):
    def __init__(self, connection):
        self.connection = connection

    @asynccontextmanager
    async def get_connection(self):
        yield self.connection


async def check(host):
    conn = await asyncpg.connect(host=host, user="appuser", database="postgres")
    try:
        await conn.execute("""
            CREATE TABLE users(user_id bigint PRIMARY KEY, first_name text,
                is_active boolean DEFAULT TRUE, is_banned boolean DEFAULT FALSE, bot_blocked_at timestamptz);
            CREATE TABLE license(user_id bigint, expires_at timestamptz, status text);
            CREATE TABLE admins(telegram_user_id bigint);
            CREATE TABLE member_profiles(user_id bigint, last_dm_at timestamptz, onboarding_stage text,
                proactive_ignored_streak int, proactive_cooldown_until timestamptz);
            CREATE TABLE club_first_week(user_id bigint, step int, msgs_group int, started_at timestamptz,
                done_at timestamptz, ended_at timestamptz, origin text, step4_variant text);
            CREATE TABLE subscription_outreach_sent(user_id bigint, outreach_slug text, sent_on_date date);
            CREATE TABLE messages(id serial, user_id bigint, role text, content text, chat_type text,
                deleted_at timestamptz, message_type text, created_at timestamptz DEFAULT NOW());
            CREATE TABLE member_profile_events(user_id bigint, event_type text, created_at timestamptz);

            INSERT INTO users(user_id) SELECT generate_series(1,7);
            INSERT INTO license SELECT generate_series(1,7), NOW()+INTERVAL '5 days', 'active';
            INSERT INTO license VALUES (1,NOW()+INTERVAL '30 days','active');
            UPDATE users SET bot_blocked_at=NOW() WHERE user_id=2;
            UPDATE users SET is_banned=TRUE WHERE user_id=3;
            INSERT INTO admins VALUES (4);
            INSERT INTO subscription_outreach_sent VALUES (
                5,'proactive_' || (NOW() AT TIME ZONE 'Europe/Moscow')::date::text,
                (NOW() AT TIME ZONE 'Europe/Moscow')::date);
            INSERT INTO member_profiles(user_id,proactive_cooldown_until)
                VALUES (6,NOW()+INTERVAL '1 day');
            INSERT INTO club_first_week(user_id,step,started_at) VALUES (7,1,NOW()-INTERVAL '1 day');
            INSERT INTO messages(user_id,role,content,chat_type,message_type,created_at)
                VALUES (1,'user','Не пишите мне','private','text',NOW()-INTERVAL '26 days'),
                       (1,'user','/menu','private','command',NOW()),
                       (1,'user','callback','private','callback',NOW()),
                       (1,'user','не личная реплика','group','text',NOW()),
                       (7,'user','Хочу поговорить','private','text',NOW()-INTERVAL '1 hour');
            INSERT INTO messages(user_id,role,content,chat_type,message_type,created_at)
                SELECT 1,'assistant','Много сообщений бота','private','text',
                    NOW()-make_interval(hours => x) FROM generate_series(1,75) x;
            INSERT INTO member_profile_events VALUES
                (1,'club_scripture_dm_sent',NOW()-INTERVAL '4 days'),
                (1,'club_digest_dm_sent',NOW()-INTERVAL '2 days'),
                (1,'stated_goals_updated',NOW()),
                (7,'club_digest_dm_sent',NOW()-INTERVAL '2 days');
        """)
        store = Store(conn)
        candidates = await store.list_proactive_candidates(limit=45)
        assert [r["user_id"] for r in candidates] == [7, 1], candidates
        assert candidates[1]["days_to_expiry"] >= 29
        history = await store.get_member_outreach_history(1)
        assert len(history) == 61
        assert history[0]["content"] == "Не пишите мне"
        assert len([r for r in history if r["role"] == "user"]) == 1
        activity = await store.get_member_outreach_activity(1)
        assert activity["unanswered"] == 2 and activity["last_sent_at"] is not None
        assert (await store.get_member_outreach_activity(7))["unanswered"] == 0
        print("PASS: duplicate licenses, blocked/banned/admin exclusions, daily reservation, cooldown, first-week priority")
        print("PASS: human refusal survives 75 bot messages; commands/callbacks/groups excluded; unanswered counts reset on human reply")
    finally:
        await conn.close()


def main():
    with tempfile.TemporaryDirectory(prefix="club-agent-sql-") as folder:
        data = str(Path(folder) / "data")
        subprocess.run([str(PG / "initdb"), "-D", data, "-A", "trust", "--no-locale"],
                       check=True, stdout=subprocess.DEVNULL)
        subprocess.run([str(PG / "pg_ctl"), "-D", data, "-l", str(Path(folder) / "pg.log"),
                        "-o", f"-k {folder} -c listen_addresses=''", "-w", "start"],
                       check=True, stdout=subprocess.DEVNULL)
        try:
            asyncio.run(check(folder))
        finally:
            subprocess.run([str(PG / "pg_ctl"), "-D", data, "-m", "fast", "-w", "stop"],
                           check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
