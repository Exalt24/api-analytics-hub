-- one id belongs to one company: customers, pools, staff and children are keyed by ids prefixed with the company code, so an id found under two companies means two tenants were mixed
select id, count(distinct company_id) as companies
from (
    select customer_id as id, company_id from {{ ref('stg_aq__customers') }}
    union all select pool_id, company_id from {{ ref('stg_aq__pools') }}
    union all select staff_id, company_id from {{ ref('stg_aq__staff') }}
    union all select child_id, company_id from {{ ref('stg_aq__children') }}
    union all select location_id, company_id from {{ ref('stg_aq__locations') }}
) as ids
group by id
having count(distinct company_id) > 1
