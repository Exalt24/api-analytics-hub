-- The "last sync" line says how old the figures on screen are: the newest synced_at of the chosen connection, or with every connection chosen the oldest of their newest ones,
-- so a store that stopped syncing is not hidden behind one that did not. This index answers that maximum for one connection by reading its end, the way
-- idx_snapshot_tenant_synced (030) does for a whole tenant.
create index if not exists idx_snapshot_connection_synced on metric_snapshot (tenant_id, connection_id, synced_at desc);
