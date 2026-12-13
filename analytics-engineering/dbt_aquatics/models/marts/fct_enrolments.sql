-- grain: one enrolment of one child in one class for one term. No name and no birth year: the child appears as an id, a level and an age band.
with attendance as (
    select
        enrolment_id,
        count(*) as sessions_listed,
        sum(case when attendance_status = 'present' then 1 else 0 end) as sessions_present,
        sum(case when attendance_status = 'absent' then 1 else 0 end) as sessions_absent,
        sum(case when attendance_status = 'cancelled_by_family' then 1 else 0 end) as sessions_cancelled_by_family,
        sum(case when attendance_status = 'school_cancelled' then 1 else 0 end) as sessions_cancelled_by_school
    from {{ ref('stg_aq__attendance') }}
    group by enrolment_id
),

last_term as (
    select company_id, max(term_seq) as last_term_seq from {{ ref('stg_aq__classes') }} group by company_id
),

child_terms as (
    select distinct e.child_id, cl.term_seq
    from {{ ref('stg_aq__enrolments') }} as e
    inner join {{ ref('stg_aq__classes') }} as cl on cl.class_id = e.class_id
),

joined as (
    select
        e.company_id,
        e.enrolment_id,
        e.child_id,
        e.class_id,
        cl.location_id,
        cl.level,
        cl.term_id,
        cl.term_seq,
        cl.term_start,
        e.status,
        cast(extract(year from cl.term_start) as {{ dbt.type_bigint() }}) - ch.birth_year as age_at_term,
        cl.price_cents as fee_cents,
        coalesce(a.sessions_listed, 0) - coalesce(a.sessions_cancelled_by_school, 0) as sessions_offered,
        coalesce(a.sessions_present, 0) as sessions_present,
        coalesce(a.sessions_absent, 0) as sessions_absent,
        coalesce(a.sessions_cancelled_by_family, 0) as sessions_cancelled_by_family,
        coalesce(a.sessions_cancelled_by_school, 0) as sessions_cancelled_by_school,
        lt.last_term_seq > cl.term_seq as next_term_exists,
        nt.child_id is not null as returned_next_term
    from {{ ref('stg_aq__enrolments') }} as e
    inner join {{ ref('stg_aq__classes') }} as cl on cl.class_id = e.class_id
    inner join {{ ref('stg_aq__children') }} as ch on ch.child_id = e.child_id
    inner join last_term as lt on lt.company_id = e.company_id
    left join attendance as a on a.enrolment_id = e.enrolment_id
    left join child_terms as nt on nt.child_id = e.child_id and nt.term_seq = cl.term_seq + 1
),

final as (
    select
        company_id,
        enrolment_id,
        child_id,
        class_id,
        location_id,
        level,
        term_id,
        term_seq,
        term_start,
        status,
        case when age_at_term < 5 then 'under 5' when age_at_term < 8 then '5 to 7' when age_at_term < 11 then '8 to 10' else '11 and over' end as age_band,
        fee_cents,
        sessions_offered,
        sessions_present,
        sessions_absent,
        sessions_cancelled_by_family,
        sessions_cancelled_by_school,
        {{ aq_safe_divide('sessions_present', 'sessions_offered') }} as attendance_rate,
        next_term_exists,
        returned_next_term
    from joined
)

select * from final
