-- one row per companies row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    company_name,
    as_of_date,
    history_start
from {{ source('aquatics', 'companies') }}
