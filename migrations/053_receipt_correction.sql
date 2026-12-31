-- A delivery typed on the wrong line, or with the wrong number, needs a way back. A receipt still only ever adds; taking units back is its own recorded step, a receipt
-- event with a negative quantity, and it is the one thing allowed to walk an order's status backwards.
--
-- Safe to run twice.

create or replace function inventory_po_guard() returns trigger language plpgsql as $$
declare
    n_lines integer;
    n_done  integer;
    n_part  integer;
begin
    if new.status is distinct from old.status then
        if current_setting('app.po_correction', true) is distinct from 'on'
           and not exists (select 1 from inventory_po_transition t where t.from_status = old.status and t.to_status = new.status) then
            raise exception 'a purchase order cannot move from % to %', old.status, new.status using errcode = 'PO001';
        end if;
        select count(*), count(*) filter (where quantity_received >= quantity_ordered), count(*) filter (where quantity_received > 0)
          into n_lines, n_done, n_part from inventory_purchase_order_line where order_id = new.id;
        if new.status = 'ordered' and n_lines = 0 then
            raise exception 'an order with no lines cannot be placed' using errcode = 'PO001';
        end if;
        if new.status = 'received' and (n_lines = 0 or n_done < n_lines) then
            raise exception 'an order is received only when every line is received in full' using errcode = 'PO001';
        end if;
        if new.status = 'partly_received' and (n_part = 0 or n_done = n_lines) then
            raise exception 'partly received needs a received quantity and a line still open' using errcode = 'PO001';
        end if;
        if new.status = 'ordered' then
            new.ordered_on := coalesce(new.ordered_on, current_date);
            if new.supplier_id is not null then
                select s.lead_time_days into new.lead_time_days from inventory_supplier s where s.id = new.supplier_id;
            end if;
            if new.lead_time_days is not null then
                new.expected_on := coalesce(new.expected_on, new.ordered_on + new.lead_time_days);
            end if;
        elsif new.status = 'confirmed' then
            new.confirmed_on := coalesce(new.confirmed_on, current_date);
        elsif new.status = 'shipped' then
            new.shipped_on := coalesce(new.shipped_on, current_date);
        elsif new.status in ('received', 'cancelled') then
            new.closed_on := coalesce(new.closed_on, current_date);
        end if;
        if old.status = 'received' then
            new.closed_on := null;
        end if;
    elsif new.expected_on is distinct from old.expected_on and old.status not in ('ordered', 'confirmed', 'shipped', 'partly_received') then
        raise exception 'the expected date of a % order cannot be changed', old.status using errcode = 'PO003';
    end if;
    new.updated_at := now();
    return new;
end
$$;

create or replace function inventory_po_line_guard() returns trigger language plpgsql as $$
declare
    s text;
begin
    select o.status into s from inventory_purchase_order o where o.id = case when tg_op = 'DELETE' then old.order_id else new.order_id end;
    if s is null then
        return case when tg_op = 'DELETE' then old else new end;   -- the order itself is going (a tenant removed), nothing left to protect
    end if;
    if tg_op = 'INSERT' then
        if s <> 'draft' then
            raise exception 'a line can be added only to a draft order, this one is %', s using errcode = 'PO003';
        end if;
        return new;
    elsif tg_op = 'DELETE' then
        if s <> 'draft' then
            raise exception 'a line can be removed only from a draft order, this one is %', s using errcode = 'PO003';
        end if;
        return old;
    end if;
    if (new.quantity_ordered, new.unit_cost_minor, new.currency) is distinct from (old.quantity_ordered, old.unit_cost_minor, old.currency) and s <> 'draft' then
        raise exception 'the quantity and cost of a line can change only on a draft order, this one is %', s using errcode = 'PO003';
    end if;
    if new.quantity_received is distinct from old.quantity_received then
        if current_setting('app.po_correction', true) = 'on' then
            return new;
        end if;
        if s not in ('ordered', 'confirmed', 'shipped', 'partly_received') then
            raise exception 'nothing can be received on a % order', s using errcode = 'PO003';
        end if;
        if new.quantity_received < old.quantity_received then
            raise exception 'a received quantity is never reduced' using errcode = 'PO004';
        end if;
    end if;
    return new;
end
$$;

create or replace function inventory_po_correct(p_order uuid, p_line bigint, p_qty integer, p_seen integer, p_by text)
returns inventory_purchase_order language plpgsql as $$
declare
    o inventory_purchase_order;
    l inventory_purchase_order_line;
    v_from text;
    v_to text;
    v_total integer;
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
    insert into inventory_po_event (tenant_id, order_id, kind, detail, by_whom)
        values (o.tenant_id, o.id, 'receipt', jsonb_build_object('line_id', p_line, 'sku', l.sku, 'quantity', -p_qty, 'total_received', v_total, 'ordered', l.quantity_ordered, 'correction', true), p_by);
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
