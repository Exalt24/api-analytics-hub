-- one row per customers row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    customer_id,
    customer_name,
    customer_type,
    location_id,
    created_on
from {{ source('aquatics', 'customers') }}
