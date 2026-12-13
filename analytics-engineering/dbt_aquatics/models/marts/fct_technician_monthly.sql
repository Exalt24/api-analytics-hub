-- grain: one technician and month. Visits per working day is visits divided by the days the technician made a visit; the repeat rate is repeat visits over scheduled ones.
with final as (
    select
        company_id,
        technician_staff_id,
        month_start,
        count(*) as visits,
        sum(case when visit_type = 'scheduled' then 1 else 0 end) as scheduled_visits,
        sum(case when is_repeat then 1 else 0 end) as repeat_visits,
        sum(case when visit_type = 'emergency' then 1 else 0 end) as emergency_visits,
        count(distinct visit_date) as working_days,
        {{ aq_safe_divide('count(*)', 'count(distinct visit_date)') }} as visits_per_working_day,
        {{ aq_safe_divide("sum(case when is_repeat then 1 else 0 end)", "sum(case when visit_type = 'scheduled' then 1 else 0 end)") }} as repeat_rate,
        sum(case when reading_in_range then 0 else 1 end) as out_of_range_visits,
        sum(minutes) as minutes_on_site
    from {{ ref('fct_service_visits') }}
    group by company_id, technician_staff_id, month_start
)

select * from final
