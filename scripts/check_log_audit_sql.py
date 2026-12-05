"""Exercise audit fixes on a temporary PostgreSQL cluster; production is untouched.

Run with biblia/venv/bin/python scripts/check_log_audit_sql.py.
Requires PostgreSQL 16 binaries; the cluster is stopped in a finally block.
"""
import asyncio, os, subprocess, tempfile
from pathlib import Path
import asyncpg
PG='/usr/lib/postgresql/16/bin/'
ROOT=Path(__file__).resolve().parents[1]
async def check(host):
 c=await asyncpg.connect(host=host, user='appuser', database='postgres')
 try:
  await c.execute('''CREATE ROLE audit_bot LOGIN;
  CREATE TABLE users(user_id bigint PRIMARY KEY, is_active bool DEFAULT true, bot_blocked_at timestamptz, start_source text, start_source_at timestamptz);
  ALTER TABLE users OWNER TO audit_bot;
  CREATE TABLE payments(id bigint PRIMARY KEY);
  ALTER TABLE payments OWNER TO audit_bot;
  CREATE TABLE scripture_challenges(id bigint PRIMARY KEY, user_id bigint, status text, next_delivery_at timestamptz, next_weekly_review_at timestamptz);
  GRANT SELECT ON scripture_challenges TO audit_bot;
  INSERT INTO users(user_id,is_active,bot_blocked_at,start_source,start_source_at) VALUES (1,true,null,'yt',now()),(2,false,now(),null,null),(3,true,null,null,null);
  INSERT INTO scripture_challenges VALUES (1,1,'active',now()-interval '1 hour',now()-interval '1 hour'),(2,2,'active',now()-interval '1 hour',now()-interval '1 hour'),(3,3,'cancelled',now()-interval '1 hour',now()-interval '1 hour');
  CREATE TABLE mailing_campaigns(id bigint, name text, status text, sent_count int, blocked_count int, failed_count int, updated_at timestamptz);
  INSERT INTO mailing_campaigns VALUES (1,'gift-2026-09-one','completed',100,5,0,now()-interval '1 day'),(2,'gift-2026-09-two','completed',100,10,0,now());''')
  migration=(ROOT/'biblia/migrations/biblia/038_prayer_voice_runtime_schema.sql').read_text()
  await c.execute(migration)
  await c.execute("UPDATE bot_runtime_settings SET value='23' WHERE key='prayer_voice_daily_limit'")
  await c.execute(migration)
  assert await c.fetchval("SELECT value FROM bot_runtime_settings WHERE key='prayer_voice_daily_limit'")=='23'
  print('PASS migration twice, preserving runtime settings',flush=True)
 finally: await c.close()
 # Use separate interpreters so sibling projects do not share Python packages.
 code='''import asyncio,asyncpg,sys
from contextlib import asynccontextmanager
from datetime import datetime,timezone
from storage.db.prayer_voice_quota import PrayerVoiceQuotaMixin
from storage.db.scripture_challenge import ScriptureChallengeMixin
from bot.services.biblia_daily_report import BibliaDailyReportCollector
class Store(PrayerVoiceQuotaMixin,ScriptureChallengeMixin):
 @asynccontextmanager
 async def get_connection(self):
  async with self.pool.acquire() as c: yield c
async def main():
 st=Store();st.pool=await asyncpg.create_pool(host=sys.argv[1],user='audit_bot',database='postgres',min_size=1,max_size=1)
 try:
  await st.ensure_prayer_voice_quota_schema();await st.ensure_prayer_voice_quota_schema()
  async with st.pool.acquire() as c:
   quota=await c.fetchval("INSERT INTO prayer_voice_quota_log(user_id,quota_day) VALUES (1,current_date) RETURNING id")
   await c.execute('DELETE FROM prayer_voice_quota_log WHERE id=$1',quota)
  assert [x['id'] for x in await st.list_challenges_due_delivery(datetime.now(timezone.utc))]==[1]
  assert [x['id'] for x in await st.list_challenges_due_weekly_review(datetime.now(timezone.utc))]==[1]
  assert await BibliaDailyReportCollector(st.pool).get_start_sources_30d()==[('yt',1)]
  print('PASS runtime schema check without DDL as non-owner; quota INSERT/DELETE; blocked daily/weekly excluded; report sources')
 finally: await st.pool.close()
asyncio.run(main())'''
 subprocess.run([str(ROOT/'biblia/venv/bin/python'),'-c',code,host],cwd=ROOT/'biblia',check=True)
 code='''import asyncio,asyncpg,sys
from contextlib import asynccontextmanager
from bot.services.gift_application_alerts import _latest_gift_mailing_block_rate
class Store:
 @asynccontextmanager
 async def get_connection(self):
  c=await asyncpg.connect(host=sys.argv[1],user='appuser',database='postgres')
  try: yield c
  finally: await c.close()
async def main():
 result=await _latest_gift_mailing_block_rate(Store());assert result['campaign_id']==2 and result['rate']==0.1
 print('PASS gift alert query on schema without finished_at; newest campaign selected')
asyncio.run(main())'''
 subprocess.run([str(ROOT/'club/venv/bin/python'),'-c',code,host],cwd=ROOT/'club',check=True)
with tempfile.TemporaryDirectory(prefix='kostya-pg-audit-') as d:
 data=d+'/data'
 subprocess.run([PG+'initdb','-D',data,'-A','trust','--no-locale'],stdout=subprocess.DEVNULL,check=True)
 subprocess.run([PG+'pg_ctl','-D',data,'-l',d+'/pg.log','-o',f"-k {d} -c listen_addresses=''",'-w','start'],stdout=subprocess.DEVNULL,check=True)
 try: asyncio.run(check(d))
 finally: subprocess.run([PG+'pg_ctl','-D',data,'-m','fast','-w','stop'],stdout=subprocess.DEVNULL,check=True)
