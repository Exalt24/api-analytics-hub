-- A run that renews a connection's token takes its turn by a time written on the row, not by a lock on the row: the lock kept one of the server's few
-- database connections for the whole call to the vendor (app/holds.py). The grants on the two tables cover the new column.
--
-- Safe to run twice.

alter table platform_connection add column if not exists renewing_until timestamptz;
alter table social_account add column if not exists renewing_until timestamptz;
