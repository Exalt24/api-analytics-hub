-- A company that sells in two currencies has money in both on one day, and the two are never added. With one row for each connection, figure and day there was
-- nowhere to put the second, so one sale in another currency stopped every sync. The currency is now part of what makes a row. Counts carry none, and
-- `nulls not distinct` keeps them at one row a day.
alter table metric_snapshot drop constraint if exists metric_snapshot_connection_id_metric_key_observed_on_key;
alter table metric_snapshot drop constraint if exists metric_snapshot_one_per_currency;
alter table metric_snapshot add constraint metric_snapshot_one_per_currency unique nulls not distinct (connection_id, metric_key, observed_on, currency);

-- The rows given for a connection, figure and day are all of that day's. A stored currency that is no longer among them belongs to a sale since changed or
-- removed (or to a company that changed its currency), and would be counted for ever if it stayed.
create or replace function upsert_snapshots(p_rows jsonb) returns integer as $$
declare
    n integer;
begin
    delete from metric_snapshot m
     using (select r.connection_id, r.metric_key, r.observed_on, array_agg(coalesce(r.currency, '')) as held
              from jsonb_to_recordset(p_rows) as r(connection_id uuid, metric_key text, observed_on date, currency char(3))
             group by r.connection_id, r.metric_key, r.observed_on) as given
     where m.connection_id = given.connection_id and m.metric_key = given.metric_key and m.observed_on = given.observed_on
       and coalesce(m.currency, '') <> all (given.held);

    insert into metric_snapshot (
        tenant_id, connection_id, metric_key, observed_on,
        value_numeric, currency, raw, synced_at
    )
    select distinct on (r.connection_id, r.metric_key, r.observed_on, r.currency)
           r.tenant_id, r.connection_id, r.metric_key, r.observed_on,
           r.value_numeric, r.currency, r.raw, now()
      from jsonb_to_recordset(p_rows) as r(
             tenant_id uuid, connection_id uuid, metric_key text,
             observed_on date, value_numeric bigint, currency char(3), raw jsonb
           )
     order by r.connection_id, r.metric_key, r.observed_on, r.currency
    on conflict (connection_id, metric_key, observed_on, currency) do update
       set value_numeric = excluded.value_numeric,
           raw           = excluded.raw,
           synced_at     = now();
    get diagnostics n = row_count;
    return n;
end;
$$ language plpgsql;
