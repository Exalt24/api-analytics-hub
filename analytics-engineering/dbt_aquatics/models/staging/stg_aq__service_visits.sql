-- one row per service visits row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    visit_id,
    pool_id,
    customer_id,
    technician_staff_id,
    visit_date,
    visit_type,
    repeat_of_visit_id,
    minutes
from {{ source('aquatics', 'service_visits') }}
