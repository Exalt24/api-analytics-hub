-- grain: one pool service visit, with its chemical reading judged against the usual ranges (free chlorine 1.0 to 3.0 ppm, pH 7.2 to 7.8, alkalinity 60 to 180 ppm).
with final as (
    select
        v.company_id,
        v.visit_id,
        v.pool_id,
        p.location_id,
        v.customer_id,
        v.technician_staff_id,
        v.visit_date,
        cast({{ dbt.date_trunc('month', 'v.visit_date') }} as date) as month_start,
        v.visit_type,
        v.visit_type = 'repeat' as is_repeat,
        v.repeat_of_visit_id,
        v.minutes,
        r.free_chlorine_x10 between 10 and 30 as chlorine_in_range,
        r.ph_x100 between 720 and 780 as ph_in_range,
        r.alkalinity_ppm between 60 and 180 as alkalinity_in_range,
        (r.free_chlorine_x10 between 10 and 30 and r.ph_x100 between 720 and 780 and r.alkalinity_ppm between 60 and 180) as reading_in_range
    from {{ ref('stg_aq__service_visits') }} as v
    inner join {{ ref('stg_aq__pools') }} as p on p.pool_id = v.pool_id
    left join {{ ref('stg_aq__chemical_readings') }} as r on r.visit_id = v.visit_id
)

select * from final
