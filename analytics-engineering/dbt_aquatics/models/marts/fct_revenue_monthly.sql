-- grain: one business line, location and month. A void invoice is counted apart and never in invoiced_cents.
with final as (
    select
        company_id,
        line,
        location_id,
        cast({{ dbt.date_trunc('month', 'invoice_date') }} as date) as month_start,
        sum(case when invoice_status <> 'void' then 1 else 0 end) as invoices,
        sum(case when invoice_status <> 'void' then amount_cents else 0 end) as invoiced_cents,
        sum(case when invoice_status = 'paid' then amount_cents else 0 end) as paid_cents,
        sum(case when invoice_status = 'open' then amount_cents else 0 end) as open_cents,
        sum(case when invoice_status = 'void' then 1 else 0 end) as voided_invoices
    from {{ ref('stg_aq__invoices') }}
    group by company_id, line, location_id, cast({{ dbt.date_trunc('month', 'invoice_date') }} as date)
)

select * from final
