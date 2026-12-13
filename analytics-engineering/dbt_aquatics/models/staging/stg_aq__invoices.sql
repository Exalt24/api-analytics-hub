-- one row per invoices row of the raw table; the columns are listed so a new raw column is a decision, not an accident
select
    company_id,
    invoice_id,
    customer_id,
    line,
    location_id,
    invoice_date,
    amount_cents,
    invoice_status,
    source_ref
from {{ source('aquatics', 'invoices') }}
