-- retention is a share of the children enrolled: never above one, never filled for the newest term, and the returners never outnumber the enrolled
select company_id, location_id, level, term_id, retention_rate, returned_next_term, children_enrolled, next_term_exists
from {{ ref('fct_enrolment_retention') }}
where retention_rate > 1
   or (not next_term_exists and (retention_rate is not null or returned_next_term is not null))
   or returned_next_term > children_enrolled
