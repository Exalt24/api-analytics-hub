-- Jobs opened and finished per day, for the ServiceM8 and ServiceTitan connectors (app/connectors/servicem8.py and servicetitan.py).
-- Safe to run twice.
insert into metric (key, label, unit, kind) values
    ('sm8_jobs_created',   'ServiceM8 jobs created',     'count', 'delta'),
    ('sm8_jobs_completed', 'ServiceM8 jobs completed',   'count', 'delta'),
    ('st_jobs_created',    'ServiceTitan jobs created',  'count', 'delta'),
    ('st_jobs_completed',  'ServiceTitan jobs completed', 'count', 'delta')
on conflict (key) do nothing;
