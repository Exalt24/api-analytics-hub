-- grain: one location. The shared location table of all three business lines.
with final as (
    select company_id, location_id, location_name, city, state
    from {{ ref('stg_aq__locations') }}
)

select * from final
