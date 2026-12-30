-- Who a receipt is from, its date and its currency, as read or as a person corrected them. `removed_at` hides a receipt a person removed; it is also set while a
-- file is being read for the first time, so a read that fails leaves nothing to see. `reading_until` lets one request at a time work on a file.
alter table receipt add column if not exists details jsonb not null default '{}';
alter table receipt add column if not exists removed_at timestamptz;
alter table receipt add column if not exists reading_until timestamptz;
