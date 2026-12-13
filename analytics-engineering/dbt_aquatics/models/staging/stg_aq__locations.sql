-- one row per locations row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    location_id,
    location_name,
    city,
    state
from {{ source('aquatics', 'locations') }}
