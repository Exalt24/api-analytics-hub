-- one row per class sessions row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    session_id,
    class_id,
    session_date,
    instructor_staff_id,
    session_status
from {{ source('aquatics', 'class_sessions') }}
