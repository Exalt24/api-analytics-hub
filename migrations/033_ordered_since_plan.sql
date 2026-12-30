-- What was ordered after a plan was worked out counts against what that plan suggests, so the same goods are not ordered twice; and a receipt entered from a screen that is out of date is refused.
--
-- WHY. A stored plan is a snapshot: its suggested quantities stay the same until the plan runs again. Orders that were open when it ran are already in its figures (inbound stock).
-- An order placed AFTERWARDS is not, so without this the draft button comes back with the same lines the moment the order is placed. What such an order holds is taken off the
-- suggestion: the quantity ordered while it is placed, confirmed, shipped, partly received or received, and only what actually arrived when it was cancelled.
--
-- Safe to run twice. Needs 021.

-- Each line of one plan: how much of its variant was ordered since the plan ran, and what is still to order. What is left after an earlier order is brought up to the supplier's
-- minimum and whole packs, as the plan's own quantities are.
create or replace function inventory_plan_still_to_order(p_run uuid)
returns table (line_id bigint, ordered_since integer, still_to_order integer) language sql stable as $$
    with placed as (
        select l.variant_id, sum(case when o.status = 'cancelled' then l.quantity_received else greatest(l.quantity_ordered, l.quantity_received) end)::integer as units
          from inventory_plan_run r
          join inventory_po_event e on e.tenant_id = r.tenant_id and e.kind = 'status' and e.to_status = 'ordered' and e.created_at > r.created_at
          join inventory_purchase_order o on o.id = e.order_id
          join inventory_purchase_order_line l on l.order_id = o.id
         where r.id = p_run and l.variant_id is not null
         group by l.variant_id
    )
    select l.id,
           coalesce(p.units, 0),
           case when coalesce(p.units, 0) = 0 then l.suggested_qty
                when l.suggested_qty <= p.units then 0
                else (ceil(greatest(l.suggested_qty - p.units, v.moq)::numeric / v.pack_size) * v.pack_size)::integer end
      from inventory_plan_line l
      join inventory_variant v on v.id = l.variant_id
      left join placed p on p.variant_id = l.variant_id
     where l.run_id = p_run
$$;

-- As in 021, with two changes: the quantities are what is still to order, and two presses at the same moment are taken one after the other, so both cannot pass the open draft check.
create or replace function inventory_po_create_from_plan(p_supplier text, p_by text) returns inventory_purchase_order language plpgsql as $$
declare
    v_tenant uuid := nullif(current_setting('app.tenant_id', true), '')::uuid;
    v_run uuid;
    v_as_of date;
    v_supplier uuid;
    v_lead integer;
    v_currencies text[];
    v_n integer;
    o inventory_purchase_order;
begin
    if v_tenant is null then
        raise exception 'no tenant is set' using errcode = 'PO404';
    end if;
    select r.id, r.as_of into v_run, v_as_of from inventory_plan_run r order by r.as_of desc limit 1;
    if v_run is null then
        raise exception 'no inventory plan is stored yet' using errcode = 'PO404';
    end if;
    select s.id, s.lead_time_days into v_supplier, v_lead from inventory_supplier s where s.name = p_supplier;
    if v_supplier is null then
        raise exception 'no supplier named %', p_supplier using errcode = 'PO404';
    end if;
    perform pg_advisory_xact_lock(hashtextextended('inventory_po:' || v_tenant::text || ':' || v_supplier::text, 0));
    if exists (select 1 from inventory_purchase_order x where x.supplier_id = v_supplier and x.status = 'draft') then
        raise exception 'a draft order for % is already open: place it or cancel it first', p_supplier using errcode = 'PO005';
    end if;
    select count(*), array_agg(distinct l.currency::text) filter (where l.currency is not null) into v_n, v_currencies
      from inventory_plan_line l join inventory_plan_still_to_order(v_run) t on t.line_id = l.id
     where l.run_id = v_run and l.supplier_name = p_supplier and l.status = 'ok' and l.needs_reorder and t.still_to_order > 0;
    if v_n = 0 then
        if exists (select 1 from inventory_plan_line l where l.run_id = v_run and l.supplier_name = p_supplier and l.status = 'ok' and l.needs_reorder and l.suggested_qty > 0) then
            raise exception 'everything the plan suggests from % was already ordered: see Purchase orders', p_supplier using errcode = 'PO005';
        end if;
        raise exception 'the plan has nothing to order from %', p_supplier using errcode = 'PO005';
    end if;
    if coalesce(array_length(v_currencies, 1), 0) > 1 then
        raise exception 'the lines for % carry more than one currency', p_supplier using errcode = 'PO005';
    end if;
    insert into inventory_purchase_order (tenant_id, supplier_id, supplier_name, currency, lead_time_days, plan_as_of, created_by)
        values (v_tenant, v_supplier, p_supplier, v_currencies[1], v_lead, v_as_of, p_by) returning * into o;
    insert into inventory_purchase_order_line (tenant_id, order_id, variant_id, sku, description, quantity_ordered, unit_cost_minor, currency)
        select v_tenant, o.id, l.variant_id, l.sku, case when l.variant_title in ('', 'Default Title') then l.product_title else l.product_title || ' - ' || l.variant_title end,
               t.still_to_order, l.unit_cost_minor, case when l.unit_cost_minor is null then null else coalesce(l.currency, v_currencies[1]) end
          from inventory_plan_line l join inventory_plan_still_to_order(v_run) t on t.line_id = l.id
         where l.run_id = v_run and l.supplier_name = p_supplier and l.status = 'ok' and l.needs_reorder and t.still_to_order > 0 order by l.sku, l.id;
    insert into inventory_po_event (tenant_id, order_id, kind, to_status, detail, by_whom)
        values (v_tenant, o.id, 'created', 'draft', jsonb_build_object('plan_as_of', v_as_of, 'lines', v_n), p_by);
    return o;
end
$$;

-- A receipt entered on a screen: `p_seen` is how many that screen showed as received on the line. When the line holds another number by now, somebody else recorded a receipt in
-- between (often the same delivery), and counting this one as well would double the stock. The order is locked first, so the line is read after any receipt in flight.
create or replace function inventory_po_receive_seen(p_order uuid, p_line bigint, p_qty integer, p_seen integer, p_allow_over boolean, p_by text, p_on date default null)
returns inventory_purchase_order language plpgsql as $$
declare
    v_received integer;
    v_name text;
begin
    perform 1 from inventory_purchase_order where id = p_order for update;
    select quantity_received, coalesce(sku, description) into v_received, v_name from inventory_purchase_order_line where id = p_line and order_id = p_order;
    if found and v_received is distinct from p_seen then
        raise exception 'a receipt for % was recorded while this page was open: % are received now, so check before recording more', v_name, v_received using errcode = 'PO007';
    end if;
    return inventory_po_receive(p_order, p_line, p_qty, p_allow_over, p_by, p_on);
end
$$;
