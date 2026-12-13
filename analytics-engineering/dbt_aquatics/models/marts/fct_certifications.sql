-- grain: one certification. days_to_expiry is counted from the company's own as-of day (companies.as_of_date), so the answer to "who expires in 30 days" is
-- the same on every run: cert_status is expired, expires_in_30_days, expires_in_31_to_90_days or valid.
with dated as (
    select
        c.company_id,
        c.certification_id,
        c.staff_id,
        s.staff_role,
        s.home_location_id as location_id,
        c.cert_type,
        c.issued_on,
        c.expires_on,
        co.as_of_date,
        {{ dbt.datediff('co.as_of_date', 'c.expires_on', 'day') }} as days_to_expiry
    from {{ ref('stg_aq__certifications') }} as c
    inner join {{ ref('stg_aq__staff') }} as s on s.staff_id = c.staff_id
    inner join {{ ref('stg_aq__companies') }} as co on co.company_id = c.company_id
),

final as (
    select
        company_id,
        certification_id,
        staff_id,
        staff_role,
        location_id,
        cert_type,
        issued_on,
        expires_on,
        as_of_date,
        days_to_expiry,
        case
            when days_to_expiry < 0 then 'expired'
            when days_to_expiry <= 30 then 'expires_in_30_days'
            when days_to_expiry <= 90 then 'expires_in_31_to_90_days'
            else 'valid'
        end as cert_status
    from dated
)

select * from final
