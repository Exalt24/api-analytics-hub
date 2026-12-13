-- one row per children row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    child_id,
    first_name,
    birth_year,
    level,
    parent_customer_id
from {{ source('aquatics', 'children') }}
