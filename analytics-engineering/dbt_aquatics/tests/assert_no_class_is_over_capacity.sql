-- no class holds more enrolments than its capacity
select e.class_id, count(*) as enrolments, max(cl.capacity) as capacity
from {{ ref('stg_aq__enrolments') }} as e
inner join {{ ref('stg_aq__classes') }} as cl on cl.class_id = e.class_id
group by e.class_id
having count(*) > max(cl.capacity)
