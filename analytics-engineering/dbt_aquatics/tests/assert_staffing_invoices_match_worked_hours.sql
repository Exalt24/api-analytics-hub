-- every staffing invoice is the hours worked at the pool's bill rate for that customer and month (a void invoice keeps its amount, so it is checked too)
with worked as (
    select p.customer_id, cast({{ dbt.date_trunc('month', 's.shift_date') }} as date) as month_start, sum((s.end_hour - s.start_hour) * p.rate_cents) as expected_cents
    from {{ ref('stg_aq__shifts') }} as s
    inner join {{ ref('stg_aq__pools') }} as p on p.pool_id = s.pool_id
    where s.shift_status = 'worked'
    group by p.customer_id, cast({{ dbt.date_trunc('month', 's.shift_date') }} as date)
)

select i.invoice_id, i.amount_cents, w.expected_cents
from {{ ref('stg_aq__invoices') }} as i
left join worked as w on w.customer_id = i.customer_id and w.month_start = cast(i.source_ref || '-01' as date)
where i.line = 'lifeguard_staffing' and i.amount_cents is distinct from w.expected_cents
