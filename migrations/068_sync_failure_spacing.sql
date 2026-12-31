-- When the last counted failure of a schedule was, so that a burst of webhooks during a short outage counts as one failure and does not pause it.
--
-- Safe to run twice.

alter table sync_schedule add column if not exists last_failed_at timestamptz;
