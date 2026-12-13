-- a repeat visit points at an earlier visit of the same pool; a visit that is not a repeat points at nothing
select v.visit_id
from {{ ref('stg_aq__service_visits') }} as v
left join {{ ref('stg_aq__service_visits') }} as o on o.visit_id = v.repeat_of_visit_id
where (v.visit_type = 'repeat' and (o.visit_id is null or o.pool_id <> v.pool_id or o.visit_date >= v.visit_date))
   or (v.visit_type <> 'repeat' and v.repeat_of_visit_id is not null)
