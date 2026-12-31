-- A placed order that holds a little less than the plan suggests is not topped up with a whole minimum order by itself.
--
-- WHY. 033 raised whatever was left to the supplier's minimum and whole packs, so ordering 200 of 204 offered 60 more at once, as a ready-made draft.
-- Now, when an order placed since the plan and not cancelled holds more than what is left, and what is left is under the smallest order the supplier takes, nothing is
-- suggested: the line is reported as slightly short, and a person may still order that smallest quantity on purpose. With no such order the rule of 033 stands.
-- An order is also counted once when a receipt taken back puts it into `ordered` a second time.
--
-- Safe to run twice. Needs 021, 033 and 060.

-- For each variant on an order placed since the plan ran: the units that order holds, and whether any such order still stands (is not cancelled).
create or replace function inventory_plan_placed(p_run uuid)
returns table (variant_id uuid, units integer, standing boolean) language sql stable as $$
    select l.variant_id, sum(case when o.status = 'cancelled' then l.quantity_received else greatest(l.quantity_ordered, l.quantity_received) end)::integer,
           bool_or(o.status <> 'cancelled')
      from inventory_plan_run r
      join inventory_purchase_order o on o.tenant_id = r.tenant_id
      join inventory_purchase_order_line l on l.order_id = o.id
     where r.id = p_run and l.variant_id is not null
       and exists (select 1 from inventory_po_event e where e.order_id = o.id and e.kind = 'status' and e.to_status = 'ordered' and e.created_at > r.created_at
                      and e.detail ->> 'by_correction' is distinct from 'true')
     group by l.variant_id
$$;

-- The lines of one plan that are slightly short: by how much, and the smallest order the supplier takes (its minimum, in whole packs).
create or replace function inventory_plan_slightly_short(p_run uuid)
returns table (line_id bigint, short_by integer, smallest_order integer) language sql stable as $$
    select l.id, l.suggested_qty - p.units, s.units
      from inventory_plan_line l
      join inventory_variant v on v.id = l.variant_id
      join inventory_plan_placed(p_run) p on p.variant_id = l.variant_id
     cross join lateral (select (ceil(greatest(v.moq, 1)::numeric / v.pack_size) * v.pack_size)::integer as units) s
     where l.run_id = p_run and p.standing and l.suggested_qty > p.units and p.units > l.suggested_qty - p.units and l.suggested_qty - p.units < s.units
$$;

-- As in 033, with one change: a slightly short line has nothing to order.
create or replace function inventory_plan_still_to_order(p_run uuid)
returns table (line_id bigint, ordered_since integer, still_to_order integer) language sql stable as $$
    select l.id,
           coalesce(p.units, 0),
           case when coalesce(p.units, 0) = 0 then l.suggested_qty
                when l.suggested_qty <= p.units or s.line_id is not null then 0
                else (ceil(greatest(l.suggested_qty - p.units, v.moq)::numeric / v.pack_size) * v.pack_size)::integer end
      from inventory_plan_line l
      join inventory_variant v on v.id = l.variant_id
      left join inventory_plan_placed(p_run) p on p.variant_id = l.variant_id
      left join inventory_plan_slightly_short(p_run) s on s.line_id = l.id
     where l.run_id = p_run
$$;

-- The deliberate order of a slightly short line: a draft holding that one variant at the smallest quantity, refused when that is no longer what the screen offered.
create or replace function inventory_po_create_short(p_variant uuid, p_quantity integer, p_by text) returns inventory_purchase_order language plpgsql as $$
declare
    v_tenant uuid := nullif(current_setting('app.tenant_id', true), '')::uuid;
    v_run uuid;
    v_as_of date;
    v_supplier uuid;
    v_name text;
    v_lead integer;
    v_smallest integer;
    l inventory_plan_line;
    o inventory_purchase_order;
begin
    if v_tenant is null then
        raise exception 'no tenant is set' using errcode = 'PO404';
    end if;
    select r.id, r.as_of into v_run, v_as_of from inventory_plan_run r order by r.as_of desc limit 1;
    select * into l from inventory_plan_line x where x.run_id = v_run and x.variant_id = p_variant and x.status = 'ok' and x.needs_reorder;
    select s.id, s.name, s.lead_time_days into v_supplier, v_name, v_lead from inventory_supplier s where s.name = l.supplier_name;
    if v_supplier is null then
        raise exception 'the plan has no such line to order' using errcode = 'PO404';
    end if;
    perform pg_advisory_xact_lock(hashtextextended('inventory_po:' || v_tenant::text || ':' || v_supplier::text, 0));
    if exists (select 1 from inventory_purchase_order x where x.supplier_id = v_supplier and x.status = 'draft') then
        raise exception 'a draft order for % is already open: place it or cancel it first', v_name using errcode = 'PO005';
    end if;
    select t.smallest_order into v_smallest from inventory_plan_slightly_short(v_run) t where t.line_id = l.id;
    if v_smallest is distinct from p_quantity then
        raise exception 'what is short changed while this page was open: look at it, then press again' using errcode = 'PO007';
    end if;
    insert into inventory_purchase_order (tenant_id, supplier_id, supplier_name, currency, lead_time_days, plan_as_of, created_by)
        values (v_tenant, v_supplier, v_name, case when l.unit_cost_minor is null then l.currency else coalesce(l.cost_currency, l.currency) end, v_lead, v_as_of, p_by)
        returning * into o;
    insert into inventory_purchase_order_line (tenant_id, order_id, variant_id, sku, description, quantity_ordered, unit_cost_minor, currency)
        values (v_tenant, o.id, l.variant_id, l.sku, case when l.variant_title in ('', 'Default Title') then l.product_title else l.product_title || ' - ' || l.variant_title end,
                v_smallest, l.unit_cost_minor, case when l.unit_cost_minor is null then null else coalesce(l.cost_currency, l.currency) end);
    insert into inventory_po_event (tenant_id, order_id, kind, to_status, detail, by_whom)
        values (v_tenant, o.id, 'created', 'draft', jsonb_build_object('plan_as_of', v_as_of, 'lines', 1), p_by);
    return o;
end
$$;
