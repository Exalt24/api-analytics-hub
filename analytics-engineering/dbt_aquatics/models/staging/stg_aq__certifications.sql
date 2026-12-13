-- one row per certifications row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    certification_id,
    staff_id,
    cert_type,
    issued_on,
    expires_on
from {{ source('aquatics', 'certifications') }}
