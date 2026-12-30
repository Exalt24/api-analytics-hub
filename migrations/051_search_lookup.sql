-- The sync writes each search query's vector as it writes the query itself, so "queries like this one" covers what was just synced.
-- 010 gave the table to the request role only.
--
-- Safe to run twice.

grant select, insert, update on query_embedding to sync_worker;

drop policy if exists worker_all_query_embedding on query_embedding;
create policy worker_all_query_embedding on query_embedding
    to sync_worker using (true) with check (true);
