-- A receipt Dropbox has not taken is kept until it has (app/automations/receipts.py): the file itself, where it is going, and when the clock next tries.
-- The row is removed once the file is filed (and linked, where links are asked for), or the receipt is removed.
--
-- Safe to run twice.

create table if not exists receipt_unfiled (
    receipt_id  uuid        primary key references receipt (id) on delete cascade,
    tenant_id   uuid        not null references tenant (id) on delete cascade,
    content     bytea       not null,
    path        text        not null,
    tries       integer     not null default 1,
    next_try_at timestamptz not null default now()
);

create index if not exists idx_receipt_unfiled_due on receipt_unfiled (next_try_at);

alter table receipt_unfiled enable row level security;
alter table receipt_unfiled force row level security;

grant select, insert, update, delete on receipt_unfiled to app_request;
-- the clock only needs to know what is due and whose it is
grant select (receipt_id, tenant_id, next_try_at) on receipt_unfiled to sync_worker;

drop policy if exists receipt_unfiled_by_tenant on receipt_unfiled;
create policy receipt_unfiled_by_tenant on receipt_unfiled
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
drop policy if exists worker_all_unfiled on receipt_unfiled;
create policy worker_all_unfiled on receipt_unfiled
    to sync_worker using (true) with check (true);

-- What was said before anything tried again: nothing holds those files, so the sentence says what files them now. Row security is lifted for the owner while
-- it is corrected.
alter table receipt no force row level security;
alter table shipment no force row level security;
update receipt set filing_problem = replace(filing_problem, ' It will be tried again.', ' Upload the same file again to file it.')
 where filed_path is null and filing_problem like '% It will be tried again.' and not exists (select 1 from receipt_unfiled u where u.receipt_id = receipt.id);
update receipt set filing_problem = 'The file is filed, but no shared link was made. ' || replace(filing_problem, ' It will be tried again.', '')
 where filed_path is not null and filing_problem like '% It will be tried again.' and not exists (select 1 from receipt_unfiled u where u.receipt_id = receipt.id);
update shipment set note = replace(note, ' It will be tried again.', ' The hub stopped after 8 tries: press Try again.')
 where status = 'failed' and note like '% It will be tried again.';
alter table receipt force row level security;
alter table shipment force row level security;
