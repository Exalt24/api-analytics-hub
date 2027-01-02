-- The picture or PDF of each receipt (app/automations/receipts.py), so that it can be opened again and a figure checked against it. It goes when the receipt is removed.
--
-- Safe to run twice.

create table if not exists receipt_file (
    receipt_id  uuid        primary key references receipt (id) on delete cascade,
    tenant_id   uuid        not null references tenant (id) on delete cascade,
    content     bytea       not null
);

alter table receipt_file enable row level security;
alter table receipt_file force row level security;

grant select, insert, update, delete on receipt_file to app_request;

drop policy if exists receipt_file_by_tenant on receipt_file;
create policy receipt_file_by_tenant on receipt_file
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
