-- Какое время уже назвали в приглашении, и отдельные письма
-- «расписание обновили» / «встреча не состоится».

ALTER TABLE air_invite_sends
    ADD COLUMN IF NOT EXISTS announced_starts_at TIMESTAMPTZ;

ALTER TABLE air_invite_sends DROP CONSTRAINT IF EXISTS air_invite_sends_kind_check;

ALTER TABLE air_invite_sends
    ADD CONSTRAINT air_invite_sends_kind_check
    CHECK (kind = ANY (ARRAY[
        'invite', 'reminder', 'recording', 'correction', 'cancel_notice'
    ]));

ALTER TABLE air_invite_sends DROP CONSTRAINT IF EXISTS air_invite_sends_uniq;

CREATE UNIQUE INDEX IF NOT EXISTS air_invite_sends_uniq_kind
    ON air_invite_sends (event_id, user_id, kind)
    WHERE kind IN ('invite', 'reminder', 'recording');

CREATE UNIQUE INDEX IF NOT EXISTS air_invite_sends_uniq_revision
    ON air_invite_sends (event_id, user_id, kind, announced_starts_at)
    WHERE kind IN ('correction', 'cancel_notice');

-- Для уже отправленных писем считаем названным текущее время в базе.
-- Дальше расхождение starts_at и announced_starts_at — повод для правки.
UPDATE air_invite_sends s
SET announced_starts_at = e.starts_at
FROM club_schedule_events e
WHERE s.event_id = e.id
  AND s.kind IN ('invite', 'reminder')
  AND s.announced_starts_at IS NULL
  AND NOT e.is_cancelled;
