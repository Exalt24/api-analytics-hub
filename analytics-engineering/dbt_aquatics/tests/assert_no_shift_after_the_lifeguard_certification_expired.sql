-- a guard whose lifeguard certification has expired never works or is booked after the expiry date
select s.shift_id, s.staff_id, s.shift_date, c.expires_on
from {{ ref('stg_aq__shifts') }} as s
inner join {{ ref('stg_aq__certifications') }} as c on c.staff_id = s.staff_id and c.cert_type = 'lifeguard'
where s.shift_date > c.expires_on
