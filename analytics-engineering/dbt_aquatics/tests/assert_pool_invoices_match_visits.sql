-- every pool service invoice is the visits of that customer and month at the pool's visit price: a scheduled visit once, an emergency visit twice, a repeat visit nothing
with visits as (
    select v.customer_id, cast({{ dbt.date_trunc('month', 'v.visit_date') }} as date) as month_start,
        sum(case v.visit_type when 'scheduled' then p.rate_cents when 'emergency' then 2 * p.rate_cents else 0 end) as expected_cents
    from {{ ref('stg_aq__service_visits') }} as v
    inner join {{ ref('stg_aq__pools') }} as p on p.pool_id = v.pool_id
    group by v.customer_id, cast({{ dbt.date_trunc('month', 'v.visit_date') }} as date)
)

select i.invoice_id, i.amount_cents, w.expected_cents
from {{ ref('stg_aq__invoices') }} as i
left join visits as w on w.customer_id = i.customer_id and w.month_start = cast(i.source_ref || '-01' as date)
where i.line = 'pool_service' and i.amount_cents is distinct from w.expected_cents
