-- one row per enrolments row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    enrolment_id,
    child_id,
    class_id,
    enrolled_on,
    status,
    ended_on
from {{ source('aquatics', 'enrolments') }}
