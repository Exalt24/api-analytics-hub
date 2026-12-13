-- grain: one staffed pool and day. Coverage is hours worked against hours required; a no show and an unfilled shift are both a gap.
with per_day as (
    select
        s.company_id,
        s.pool_id,
        p.location_id,
        p.customer_id,
        s.shift_date,
        count(*) as slots_required,
        sum(case when s.shift_status = 'worked' then 1 else 0 end) as slots_worked,
        sum(case when s.shift_status = 'no_show' then 1 else 0 end) as slots_no_show,
        sum(case when s.shift_status = 'unfilled' then 1 else 0 end) as slots_unfilled,
        sum(s.end_hour - s.start_hour) as hours_required,
        sum(case when s.shift_status = 'worked' then s.end_hour - s.start_hour else 0 end) as hours_worked
    from {{ ref('stg_aq__shifts') }} as s
    inner join {{ ref('stg_aq__pools') }} as p on p.pool_id = s.pool_id
    group by s.company_id, s.pool_id, p.location_id, p.customer_id, s.shift_date
),

final as (
    select
        company_id,
        pool_id,
        location_id,
        customer_id,
        shift_date,
        slots_required,
        slots_worked,
        slots_no_show,
        slots_unfilled,
        hours_required,
        hours_worked,
        hours_required - hours_worked as hours_gap,
        {{ aq_safe_divide('hours_worked', 'hours_required') }} as coverage_pct,
        hours_worked < hours_required as has_gap
    from per_day
)

select * from final
