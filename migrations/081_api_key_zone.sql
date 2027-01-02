-- The time zone a key's last day was chosen in (app/access_rules.py), so the key works to the end of that day there. Keys made before this keep UTC.
-- Safe to run twice.
alter table api_key add column if not exists stops_zone text;
