---
type: readme
updated: 2026-12-19
---
*A logistics data slice: 3PL webhooks, an incremental Postgres to BigQuery load, a Pub/Sub micro-batch consumer, partitioned BigQuery tables and pipeline health alerts.*

Everything here is invented data. The 3PL sender, Pub/Sub (the emulator) and Slack are stand-ins; Postgres and BigQuery are real (local container, and the free sandbox of one Google project).

| Piece | File | What it does |
|---|---|---|
| 3PL webhooks | `webhook_receiver.py`, `stand_in_3pl.py` | Checks an HMAC-SHA256 signature over timestamp and body, refuses stale timestamps, dedupes by delivery id, lands the raw event and projects it in one transaction. The stand-in sender signs, retries a 5xx with the same delivery id and redelivers. It follows the common webhook convention, not one provider's headers or payloads |
| Postgres to BigQuery | `pg_to_bq.py`, `sinks.py` | Watermark on (updated_at, key) with a lookback overlap, a load job into a staging table and a keep-newest-per-key upsert; the watermark moves only after the sink accepted the batch. The source is a local Postgres standing in for AlloyDB (same wire protocol and SQL). It is not change data capture: deletes and updates that skip `updated_at` are not seen |
| Event stream | `stream_consumer.py` | Pulls Pub/Sub messages into micro-batches, loads each batch in one BigQuery load job, acknowledges only after the load worked, dead letters invalid messages with the reason. Tested on the Pub/Sub emulator |
| Partitioning and cost | `bq_partitioning.py` | The same 400,000 events in a flat table and in one partitioned by day on `event_ts` and clustered on `tenant_id`, `event_type`, with a required partition filter; the same query on both, bytes read from the dry run and the finished job |
| Tenant isolation in BigQuery | `bq_row_access.py` | A row access policy limits a grantee to one tenant's rows: the same query sees all tenants before it and only `t07` with it, and dropping it brings the others back ([run](https://github.com/Exalt24/api-analytics-hub/blob/main/docs/test-runs/2026-12-19-bigquery-row-access.txt)). One Google login stood in for every tenant, so this shows the filter, not two separate logins |
| Pipeline health | `monitor.py` | Freshness, event volume, failed or missing runs and warehouse lag, posted to a Slack style webhook once per cooldown per alert key |
| Warehouse domain | `common.py`, `generate.py` | Shipments, inventory movements and a WMS snapshot with planted count variances; `mart_inventory_reconciliation` (ledger on hand against the WMS count) and `mart_shipment_cycle` |

**Measured on BigQuery** ([run](https://github.com/Exalt24/api-analytics-hub/blob/main/docs/test-runs/2026-12-19-bigquery-partitioning.txt)): the query for one tenant and one week reads 10.6 MB on the flat table and 0.82 MB on the partitioned, clustered one (13 times less, same answer). The billed figure is 11.5 MB against 10.5 MB because BigQuery bills at least 10 MB a query, so at this size the saving shows in bytes processed and not in the bill. A query with no partition filter on the partitioned table is refused by the service, and a query over a 1 MB `maximum_bytes_billed` cap fails instead of running.

**End to end** ([run](https://github.com/Exalt24/api-analytics-hub/blob/main/docs/test-runs/2026-12-19-logistics-end-to-end.txt)): 60 accepted webhook deliveries (10 of them redeliveries) and 3 forged ones refused; 400 shipments and 893 movements loaded to BigQuery and counted equal on both sides; a second run re-read only the overlap and changed nothing; 300 stream events loaded from 334 messages (30 duplicates collapsed, 4 dead lettered); a broken pipeline raised two alerts and the next run inside the cooldown raised none.

**Tests.** `test_logistics.py` (38, need the Postgres container) and `test_stream_emulator.py` (2, need the emulator). The incremental load has a seeded property test: over 12 random histories of inserts, updates, late commits, sink failures and loader runs, the warehouse copy equals the source. `mutation_check.py` breaks 11 guards one at a time in a temporary copy and requires a red suite.

**Limits.** The sandbox refuses DML, so there is no MERGE: the upsert rewrites the whole table each batch, which is fine for a demo and wrong at scale (with billing on, use MERGE; that path was not run). The sandbox also forbids streaming inserts, which is why the stream loads in batches. Not run: a real AlloyDB cluster, the real Pub/Sub service, Kafka or Kinesis, a real 3PL, Looker over these tables.

```
docker run -d --name ae-logistics-pg -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=logi -p 5452:5432 postgres:17-alpine
docker run -d --name ae-pubsub-emu -p 8681:8681 thekevjames/gcloud-pubsub-emulator:latest
PUBSUB_EMULATOR_HOST=localhost:8681 analytics-engineering/dbt/.venv/Scripts/python -m pytest analytics-engineering/logistics -q
```
