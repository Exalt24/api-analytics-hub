-- grain: one customer. The three business lines share this table, so a family that also has its home pool serviced is ONE row with is_cross_sell true.
with swim as (
    select distinct parent_customer_id as customer_id from {{ ref('stg_aq__children') }}
),

used as (
    select customer_id, line from {{ ref('stg_aq__pools') }} where customer_id is not null and line <> 'swim_school'
    union
    select customer_id, 'swim_school' as line from swim
),

lines as (
    select
        customer_id,
        count(*) as lines_used,
        max(case when line = 'swim_school' then 1 else 0 end) as swim,
        max(case when line = 'lifeguard_staffing' then 1 else 0 end) as staffing,
        max(case when line = 'pool_service' then 1 else 0 end) as service
    from used
    group by customer_id
),

final as (
    select
        c.company_id,
        c.customer_id,
        c.customer_name,
        c.customer_type,
        c.location_id,
        c.created_on,
        coalesce(l.swim, 0) = 1 as uses_swim_school,
        coalesce(l.staffing, 0) = 1 as uses_lifeguard_staffing,
        coalesce(l.service, 0) = 1 as uses_pool_service,
        coalesce(l.lines_used, 0) as lines_used,
        coalesce(l.lines_used, 0) > 1 as is_cross_sell
    from {{ ref('stg_aq__customers') }} as c
    left join lines as l on l.customer_id = c.customer_id
)

select * from final
