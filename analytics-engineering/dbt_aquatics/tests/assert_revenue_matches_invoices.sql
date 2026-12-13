-- the revenue mart must add back to the invoices it was built from, company by company: invoiced money is every invoice that is not void
select r.company_id, r.mart_cents, i.invoice_cents
from (select company_id, sum(invoiced_cents) as mart_cents from {{ ref('fct_revenue_monthly') }} group by company_id) as r
inner join (select company_id, sum(amount_cents) as invoice_cents from {{ ref('stg_aq__invoices') }} where invoice_status <> 'void' group by company_id) as i on i.company_id = r.company_id
where r.mart_cents <> i.invoice_cents
union all
select company_id, null, sum(amount_cents) from {{ ref('stg_aq__invoices') }} where invoice_status <> 'void'
  and company_id not in (select company_id from {{ ref('fct_revenue_monthly') }}) group by company_id
