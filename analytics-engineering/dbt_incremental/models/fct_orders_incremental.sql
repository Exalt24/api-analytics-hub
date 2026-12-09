{#
  grain: one order. An incremental model on Postgres: each run reads only the raw rows loaded since the newest row already here, less a lookback, and replaces the orders it
  finds by order_id (delete+insert on the unique key). So:
    - a new order is added, a changed order (same order_id, later _loaded_at) replaces its old row, and a row read twice leaves one row;
    - the lookback (var lookback_hours, default 6) re-reads a little before the watermark, so a row that landed late inside that window is not missed. A row that lands later
      than the lookback behind the watermark is NOT picked up; `dbt run --full-refresh` rebuilds from everything, and the test proves the two give the same table.
  Postgres only: the delete+insert strategy and the interval syntax are not written for BigQuery here.
#}
{{ config(materialized='incremental', unique_key='order_id', incremental_strategy='delete+insert') }}

select
    order_id,
    customer_id,
    placed_at,
    cast(placed_at as date) as order_date,
    currency,
    financial_status,
    channel,
    _loaded_at
from {{ source('shop', 'orders') }}
{% if is_incremental() %}
where _loaded_at >= (select max(_loaded_at) from {{ this }}) - interval '{{ var("lookback_hours", 6) }} hours'
{% endif %}
