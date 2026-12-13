-- one row per pools row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    pool_id,
    location_id,
    customer_id,
    pool_name,
    line,
    pool_kind,
    rate_cents
from {{ source('aquatics', 'pools') }}
