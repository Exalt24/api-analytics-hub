-- one row per staff row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    staff_id,
    staff_name,
    staff_role,
    home_location_id,
    hired_on
from {{ source('aquatics', 'staff') }}
