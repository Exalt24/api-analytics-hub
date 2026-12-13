-- the attendance rate is a share between zero and one and the sessions of an enrolment add up
select enrolment_id
from {{ ref('fct_enrolments') }}
where attendance_rate > 1 or attendance_rate < 0
   or sessions_present + sessions_absent + sessions_cancelled_by_family > sessions_offered
