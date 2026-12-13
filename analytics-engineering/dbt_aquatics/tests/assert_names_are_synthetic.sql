-- every name in the sample is plainly synthetic: "Family 0007", "Child 0012", "Staff 003". A name that does not follow that shape fails.
select 'customer' as kind, customer_name as name from {{ ref('stg_aq__customers') }}
where not (customer_name like 'Family %' or customer_name like 'Facility %' or customer_name like 'Property %' or customer_name like 'Business %')
union all
select 'child', first_name from {{ ref('stg_aq__children') }} where first_name not like 'Child %'
union all
select 'staff', staff_name from {{ ref('stg_aq__staff') }} where staff_name not like 'Staff %'
