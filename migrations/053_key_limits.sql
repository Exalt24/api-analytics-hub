-- What one access key may do beyond its role (app/access_rules.py): the last day it works, whether it may download files, and the first month of
-- reports it may see. The defaults are no limit, so every key made before this stays as it was.
alter table api_key add column if not exists stops_on date;
alter table api_key add column if not exists downloads boolean not null default true;
alter table api_key add column if not exists reports_from text check (reports_from ~ '^[0-9]{4}-(0[1-9]|1[0-2])$');
