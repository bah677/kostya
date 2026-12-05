-- Runtime code only checks the schema; privileged DDL belongs in deployment.
BEGIN;

        CREATE TABLE IF NOT EXISTS bot_runtime_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        INSERT INTO bot_runtime_settings (key, value)
        VALUES ('prayer_voice_daily_limit', '5')
        ON CONFLICT (key) DO NOTHING;
        INSERT INTO bot_runtime_settings (key, value)
        VALUES ('prayer_voice_per_user_daily', '2')
        ON CONFLICT (key) DO NOTHING;
        CREATE TABLE IF NOT EXISTS prayer_voice_quota_log (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL,
            quota_day DATE NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS idx_prayer_voice_quota_day
            ON prayer_voice_quota_log (quota_day);
        CREATE TABLE IF NOT EXISTS prayer_voice_period (
            quota_day DATE PRIMARY KEY,
            limit_slots INTEGER NOT NULL,
            computed_slots INTEGER NOT NULL DEFAULT 0,
            min_floor INTEGER NOT NULL DEFAULT 0,
            revenue_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
            revenue_rub DOUBLE PRECISION NOT NULL DEFAULT 0,
            carryover_slots INTEGER NOT NULL DEFAULT 0,
            locked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        ALTER TABLE prayer_voice_period
            ADD COLUMN IF NOT EXISTS carryover_slots INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE users
            ADD COLUMN IF NOT EXISTS prayer_voice_unlock_pending BOOLEAN NOT NULL DEFAULT FALSE;
        ALTER TABLE users
            ADD COLUMN IF NOT EXISTS prayer_last_text TEXT;
        ALTER TABLE users
            ADD COLUMN IF NOT EXISTS prayer_last_text_at TIMESTAMPTZ;
        ALTER TABLE users
            ADD COLUMN IF NOT EXISTS prayer_voice_bonus INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE payments
            ADD COLUMN IF NOT EXISTS purpose TEXT;
        ALTER TABLE payments
            ADD COLUMN IF NOT EXISTS counts_for_voice_pool BOOLEAN NOT NULL DEFAULT TRUE;

DO $$
DECLARE app_role name;
        quota_seq text;
BEGIN
    -- Works for both RU and ES: grant to the owner of this database's users.
    SELECT tableowner INTO STRICT app_role FROM pg_tables
    WHERE schemaname = 'public' AND tablename = 'users';
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON bot_runtime_settings, prayer_voice_quota_log, prayer_voice_period TO %I', app_role);
    quota_seq := pg_get_serial_sequence('prayer_voice_quota_log', 'id');
    IF quota_seq IS NOT NULL THEN
        EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE %s TO %I', quota_seq, app_role);
    END IF;
END $$;
COMMIT;
