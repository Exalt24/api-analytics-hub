-- A caller waiting on an application run (an n8n Wait node) is told once when the run ends. If it is restarting at that moment it never hears, and
-- nothing else would tell it. callback_owed holds the addresses still to be told: set by the database as a run ends, emptied as each answers.
alter table application_run add column if not exists callback_owed text;

create or replace function application_run_owes() returns trigger language plpgsql as $$
begin
    if new.state in ('submitted', 'failed', 'manual', 'filled') and old.state is distinct from new.state then
        new.callback_owed := new.resume_url;
    end if;
    return new;
end $$;

drop trigger if exists application_run_owes on application_run;
create trigger application_run_owes before update on application_run for each row execute function application_run_owes();

create index if not exists idx_application_run_unfinished on application_run (updated_at) where state = 'filling' or callback_owed is not null;

-- the sweep that ends stale runs and tells the waiting callers looks across accounts, as the sync clock does
drop policy if exists application_run_worker on application_run;
create policy application_run_worker on application_run to sync_worker using (true) with check (true);
grant select, update on application_run to sync_worker;
