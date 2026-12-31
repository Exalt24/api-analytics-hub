-- Which connected store a product and its sales were read from, so that removing a store with its figures takes them with it; a cost's own currency beside the currency of
-- the sales; and a taken back receipt dated as the receipt it undoes.
--
-- WHY. A store connected by mistake could not be got out of the plan. A supplier's price in another currency was written over the currency of the sales, so a dollar shop's
-- sales were shown as yuan. A receipt typed before the stock was read and taken back after it was counted as goods leaving the shelf, which ordered them a second time.
--
-- Safe to run twice. Needs 020, 021, 033 and 053.

alter table inventory_variant add column if not exists connection_id uuid references platform_connection (id) on delete cascade;
alter table inventory_order_line add column if not exists connection_id uuid references platform_connection (id) on delete cascade;
alter table inventory_plan_line add column if not exists cost_currency char(3);
create index if not exists idx_inventory_variant_connection on inventory_variant (connection_id);
create index if not exists idx_inventory_order_line_connection on inventory_order_line (connection_id);

-- As in 033, with one change: the order is in the currency of the costs on it. A line with no cost has no say, and a plan line made before this file holds its cost's
-- currency in `currency`.
create or replace function inventory_po_create_from_plan(p_supplier text, p_by text) returns inventory_purchase_order language plpgsql as $$
declare
    v_tenant uuid := nullif(current_setting('app.tenant_id', true), '')::uuid;
    v_run uuid;
    v_as_of date;
    v_supplier uuid;
    v_lead integer;
    v_costs text[];
    v_sales text;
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
    select count(*),
           array_agg(distinct coalesce(l.cost_currency, l.currency)::text) filter (where l.unit_cost_minor is not null and coalesce(l.cost_currency, l.currency) is not null),
           max(l.currency::text)
      into v_n, v_costs, v_sales
      from inventory_plan_line l join inventory_plan_still_to_order(v_run) t on t.line_id = l.id
     where l.run_id = v_run and l.supplier_name = p_supplier and l.status = 'ok' and l.needs_reorder and t.still_to_order > 0;
    if v_n = 0 then
        if exists (select 1 from inventory_plan_line l where l.run_id = v_run and l.supplier_name = p_supplier and l.status = 'ok' and l.needs_reorder and l.suggested_qty > 0) then
            raise exception 'everything the plan suggests from % was already ordered: see Purchase orders', p_supplier using errcode = 'PO005';
        end if;
        raise exception 'the plan has nothing to order from %', p_supplier using errcode = 'PO005';
    end if;
    if coalesce(array_length(v_costs, 1), 0) > 1 then
        raise exception 'the lines for % carry more than one currency (%): give their costs one currency under Suppliers and lead times', p_supplier, array_to_string(v_costs, ', ')
            using errcode = 'PO005';
    end if;
    insert into inventory_purchase_order (tenant_id, supplier_id, supplier_name, currency, lead_time_days, plan_as_of, created_by)
        values (v_tenant, v_supplier, p_supplier, coalesce(v_costs[1], v_sales), v_lead, v_as_of, p_by) returning * into o;
    insert into inventory_purchase_order_line (tenant_id, order_id, variant_id, sku, description, quantity_ordered, unit_cost_minor, currency)
        select v_tenant, o.id, l.variant_id, l.sku, case when l.variant_title in ('', 'Default Title') then l.product_title else l.product_title || ' - ' || l.variant_title end,
               t.still_to_order, l.unit_cost_minor, case when l.unit_cost_minor is null then null else coalesce(l.cost_currency, l.currency) end
          from inventory_plan_line l join inventory_plan_still_to_order(v_run) t on t.line_id = l.id
         where l.run_id = v_run and l.supplier_name = p_supplier and l.status = 'ok' and l.needs_reorder and t.still_to_order > 0 order by l.sku, l.id;
    insert into inventory_po_event (tenant_id, order_id, kind, to_status, detail, by_whom)
        values (v_tenant, o.id, 'created', 'draft', jsonb_build_object('plan_as_of', v_as_of, 'lines', v_n), p_by);
    return o;
end
$$;

-- As in 053, with one change: what is taken back is taken from the latest receipts still standing, and each step says which receipt it undoes and when that one was
-- recorded. Whatever asks "what arrived after this moment" reads that time, so undoing an old receipt never counts as goods leaving the shelf today.
create or replace function inventory_po_correct(p_order uuid, p_line bigint, p_qty integer, p_seen integer, p_by text)
returns inventory_purchase_order language plpgsql as $$
declare
    o inventory_purchase_order;
    l inventory_purchase_order_line;
    r record;
    v_from text;
    v_to text;
    v_total integer;
    v_left integer;
    v_take integer;
    v_done integer;
    v_part integer;
    v_lines integer;
begin
    select * into o from inventory_purchase_order where id = p_order for update;
    if not found then
        raise exception 'no such purchase order' using errcode = 'PO404';
    end if;
    if o.status not in ('partly_received', 'received') then
        raise exception 'a % order has no received units to take back', o.status using errcode = 'PO003';
    end if;
    select * into l from inventory_purchase_order_line where id = p_line and order_id = p_order for update;
    if not found then
        raise exception 'no such line on this order' using errcode = 'PO404';
    end if;
    if l.quantity_received is distinct from p_seen then
        raise exception 'a receipt for % was recorded while this page was open: % are received now, so check before correcting', coalesce(l.sku, l.description), l.quantity_received using errcode = 'PO007';
    end if;
    if p_qty is null or p_qty <= 0 or p_qty > l.quantity_received then
        raise exception 'take back from 1 to % of %', l.quantity_received, coalesce(l.sku, l.description) using errcode = 'PO006';
    end if;
    v_total := l.quantity_received - p_qty;
    v_from := o.status;
    perform set_config('app.po_correction', 'on', true);
    update inventory_purchase_order_line set quantity_received = v_total, over_received = v_total > quantity_ordered where id = p_line;
    v_left := p_qty;
    for r in
        select e.id, e.created_at,
               (e.detail ->> 'quantity')::integer + coalesce((select sum((c.detail ->> 'quantity')::integer) from inventory_po_event c
                    where c.order_id = e.order_id and c.kind = 'receipt' and (c.detail ->> 'receipt_id')::bigint = e.id), 0)::integer as standing
          from inventory_po_event e
         where e.order_id = p_order and e.kind = 'receipt' and (e.detail ->> 'line_id')::bigint = p_line and (e.detail ->> 'quantity')::integer > 0
         order by e.id desc
    loop
        exit when v_left = 0;
        continue when r.standing <= 0;
        v_take := least(v_left, r.standing);
        v_left := v_left - v_take;
        insert into inventory_po_event (tenant_id, order_id, kind, detail, by_whom)
            values (o.tenant_id, o.id, 'receipt', jsonb_build_object('line_id', p_line, 'sku', l.sku, 'quantity', -v_take, 'total_received', v_total + v_left,
                    'ordered', l.quantity_ordered, 'correction', true, 'receipt_id', r.id, 'receipt_at', r.created_at), p_by);
    end loop;
    if v_left > 0 then
        -- received without a receipt on record: taken back as of now
        insert into inventory_po_event (tenant_id, order_id, kind, detail, by_whom)
            values (o.tenant_id, o.id, 'receipt', jsonb_build_object('line_id', p_line, 'sku', l.sku, 'quantity', -v_left, 'total_received', v_total,
                    'ordered', l.quantity_ordered, 'correction', true), p_by);
    end if;
    select count(*), count(*) filter (where quantity_received >= quantity_ordered), count(*) filter (where quantity_received > 0)
      into v_lines, v_done, v_part from inventory_purchase_order_line where order_id = p_order;
    if v_done = v_lines then
        v_to := 'received';
    elsif v_part > 0 then
        v_to := 'partly_received';
    else
        -- nothing is received any more: the order goes back to where it stood before its first receipt
        select e.from_status into v_to from inventory_po_event e
         where e.order_id = p_order and e.kind = 'status' and e.detail ->> 'by_receipt' = 'true' order by e.id limit 1;
        v_to := coalesce(v_to, 'ordered');
    end if;
    if v_to <> v_from then
        update inventory_purchase_order set status = v_to where id = p_order returning * into o;
        insert into inventory_po_event (tenant_id, order_id, kind, from_status, to_status, detail, by_whom)
            values (o.tenant_id, o.id, 'status', v_from, o.status, jsonb_build_object('by_correction', true), p_by);
    else
        update inventory_purchase_order set updated_at = now() where id = p_order returning * into o;
    end if;
    perform set_config('app.po_correction', 'off', true);
    return o;
end
$$;

-- A product the shop no longer returns keeps its history and is left out of the plan.
alter table inventory_variant add column if not exists gone_at timestamptz;

-- Removing a connected store with its figures takes its stock alerts and their waiting messages too. Only that removal may delete an alert, and nothing may change one.
create or replace function inventory_alert_keep() returns trigger language plpgsql as $$
begin
    if tg_op = 'DELETE' and current_setting('inventory.removing_store', true) = 'on' then
        return old;
    end if;
    raise exception '% is append only: % refused', tg_table_name, tg_op;
end
$$;

drop trigger if exists inventory_alert_append_only on inventory_alert;
create trigger inventory_alert_append_only before update or delete on inventory_alert
    for each row execute function inventory_alert_keep();
alter table inventory_alert_outbox drop constraint if exists inventory_alert_outbox_event_id_fkey;
alter table inventory_alert_outbox add constraint inventory_alert_outbox_event_id_fkey foreign key (event_id) references inventory_alert (id) on delete cascade;
