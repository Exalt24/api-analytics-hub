-- an enrolment has exactly one swim school invoice, for the class's term price, billed to the child's parent
select e.enrolment_id, count(i.invoice_id) as invoices
from {{ ref('stg_aq__enrolments') }} as e
inner join {{ ref('stg_aq__classes') }} as cl on cl.class_id = e.class_id
inner join {{ ref('stg_aq__children') }} as ch on ch.child_id = e.child_id
left join {{ ref('stg_aq__invoices') }} as i
    on i.line = 'swim_school' and i.source_ref = e.enrolment_id and i.amount_cents = cl.price_cents and i.customer_id = ch.parent_customer_id
group by e.enrolment_id
having count(i.invoice_id) <> 1
