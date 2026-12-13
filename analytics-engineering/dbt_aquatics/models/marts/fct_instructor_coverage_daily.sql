-- grain: one location and day on which classes were scheduled. A session with no instructor is cancelled for the families, so it counts as a coverage gap.
with per_day as (
    select
        cl.company_id,
        cl.location_id,
        s.session_date,
        count(*) as sessions_scheduled,
        sum(case when s.session_status = 'held' then 1 else 0 end) as sessions_held,
        sum(case when s.session_status = 'cancelled_weather' then 1 else 0 end) as sessions_cancelled_weather,
        sum(case when s.session_status = 'cancelled_no_instructor' then 1 else 0 end) as sessions_cancelled_no_instructor
    from {{ ref('stg_aq__class_sessions') }} as s
    inner join {{ ref('stg_aq__classes') }} as cl on cl.class_id = s.class_id
    group by cl.company_id, cl.location_id, s.session_date
),

final as (
    select
        company_id,
        location_id,
        session_date,
        sessions_scheduled,
        sessions_held,
        sessions_cancelled_weather,
        sessions_cancelled_no_instructor,
        sessions_cancelled_no_instructor > 0 as has_gap
    from per_day
)

select * from final
