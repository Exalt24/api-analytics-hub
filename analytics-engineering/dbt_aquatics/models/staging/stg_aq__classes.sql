-- one row per classes row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    class_id,
    location_id,
    pool_id,
    level,
    term_id,
    term_seq,
    term_start,
    weekday,
    start_hour,
    capacity,
    instructor_staff_id,
    price_cents
from {{ source('aquatics', 'classes') }}
