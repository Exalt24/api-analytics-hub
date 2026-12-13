-- one row per shifts row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    shift_id,
    pool_id,
    shift_date,
    start_hour,
    end_hour,
    staff_id,
    shift_status
from {{ source('aquatics', 'shifts') }}
