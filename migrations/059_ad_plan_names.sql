-- The names of the ads and ad sets a plan judged, as the account had them when it was made, so a plan reads by name and not by a 15 digit id.
alter table ad_plan add column if not exists names jsonb not null default '{}';
