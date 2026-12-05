-- Original occurrence date survives one-off moves to a different day.
ALTER TABLE club_schedule_events ADD COLUMN IF NOT EXISTS series_day DATE;
UPDATE club_schedule_events SET series_day = (starts_at AT TIME ZONE 'Europe/Moscow')::date
WHERE series_id IS NOT NULL AND series_day IS NULL;

-- Identify the message being corrected, including a return to a previous time.
ALTER TABLE air_invite_sends ADD COLUMN IF NOT EXISTS corrects_send_id BIGINT;
DROP INDEX IF EXISTS air_invite_sends_uniq_revision;
CREATE UNIQUE INDEX IF NOT EXISTS air_invite_sends_revision_of
    ON air_invite_sends (event_id,user_id,corrects_send_id) WHERE corrects_send_id IS NOT NULL;
ALTER TABLE air_invite_sends ADD COLUMN IF NOT EXISTS delivery_status TEXT NOT NULL DEFAULT 'sent';
