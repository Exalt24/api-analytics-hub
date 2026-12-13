-- grain: one location, level and term. Enrolment, class capacity, the waitlist and retention (the share of the term's children who enrolled again the next term).
-- Retention is empty for the newest term, which has no next term yet, and never counted as zero.
with last_term as (
    select company_id, max(term_seq) as last_term_seq from {{ ref('stg_aq__classes') }} group by company_id
),

classes as (
    select
        c.company_id,
        c.location_id,
        c.level,
        c.term_id,
        min(c.term_seq) as term_seq,
        min(c.term_start) as term_start,
        count(*) as classes,
        sum(c.capacity) as capacity,
        min(lt.last_term_seq) as last_term_seq
    from {{ ref('stg_aq__classes') }} as c
    inner join last_term as lt on lt.company_id = c.company_id
    group by c.company_id, c.location_id, c.level, c.term_id
),

enrolled as (
    select
        company_id,
        location_id,
        level,
        term_id,
        count(distinct child_id) as children_enrolled,
        sum(case when status = 'dropped' then 1 else 0 end) as dropped_mid_term,
        sum(case when returned_next_term then 1 else 0 end) as returned_next_term,
        sum(sessions_present) as sessions_present,
        sum(sessions_offered) as sessions_offered,
        sum(sessions_cancelled_by_family) as sessions_cancelled_by_family,
        sum(fee_cents) as fees_cents
    from {{ ref('fct_enrolments') }}
    group by company_id, location_id, level, term_id
),

waitlisted as (
    select c.company_id, c.location_id, c.level, c.term_id, count(distinct w.child_id) as children_waitlisted
    from {{ ref('stg_aq__waitlist') }} as w
    inner join {{ ref('stg_aq__classes') }} as c on c.class_id = w.class_id
    group by c.company_id, c.location_id, c.level, c.term_id
),

final as (
    select
        c.company_id,
        c.location_id,
        c.level,
        c.term_id,
        c.term_seq,
        c.term_start,
        c.classes,
        c.capacity,
        coalesce(e.children_enrolled, 0) as children_enrolled,
        coalesce(w.children_waitlisted, 0) as children_waitlisted,
        coalesce(e.dropped_mid_term, 0) as dropped_mid_term,
        coalesce(e.sessions_cancelled_by_family, 0) as sessions_cancelled_by_family,
        coalesce(e.fees_cents, 0) as fees_cents,
        {{ aq_safe_divide('coalesce(e.children_enrolled, 0)', 'c.capacity') }} as fill_rate,
        {{ aq_safe_divide('e.sessions_present', 'e.sessions_offered') }} as attendance_rate,
        c.term_seq < c.last_term_seq as next_term_exists,
        case when c.term_seq < c.last_term_seq then coalesce(e.returned_next_term, 0) end as returned_next_term,
        case when c.term_seq < c.last_term_seq then {{ aq_safe_divide('coalesce(e.returned_next_term, 0)', 'e.children_enrolled') }} end as retention_rate
    from classes as c
    left join enrolled as e on e.company_id = c.company_id and e.location_id = c.location_id and e.level = c.level and e.term_id = c.term_id
    left join waitlisted as w on w.company_id = c.company_id and w.location_id = c.location_id and w.level = c.level and w.term_id = c.term_id
)

select * from final
