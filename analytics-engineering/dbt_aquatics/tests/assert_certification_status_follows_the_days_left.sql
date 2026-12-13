-- the certification status follows the days left: expired below zero, within 30 days, within 90, otherwise valid
select certification_id, days_to_expiry, cert_status
from {{ ref('fct_certifications') }}
where (cert_status = 'expired') <> (days_to_expiry < 0)
   or (cert_status = 'expires_in_30_days') <> (days_to_expiry between 0 and 30)
   or (cert_status = 'expires_in_31_to_90_days') <> (days_to_expiry between 31 and 90)
