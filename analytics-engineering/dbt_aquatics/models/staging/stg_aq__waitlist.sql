-- one row per waitlist row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    waitlist_id,
    child_id,
    class_id,
    joined_on,
    waitlist_status
from {{ source('aquatics', 'waitlist') }}
