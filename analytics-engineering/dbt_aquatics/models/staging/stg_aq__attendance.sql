-- one row per attendance row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    attendance_id,
    enrolment_id,
    session_id,
    attendance_status
from {{ source('aquatics', 'attendance') }}
