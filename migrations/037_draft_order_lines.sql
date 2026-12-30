-- A draft purchase order can be changed before it is placed: a line's quantity, or the line taken off. Each change is written to the order's events, like every other thing that happens
-- to an order. Only a draft: inventory_po_line_guard (021) already refuses it for any other status, and this says so in words a person can act on.
--
-- Safe to run twice. Needs 033.

alter table inventory_po_event drop constraint if exists inventory_po_event_kind_check;
alter table inventory_po_event add constraint inventory_po_event_kind_check check (kind in ('created', 'status', 'expected_on', 'receipt', 'line'));

-- p_qty is the new quantity, 0 to take the line off. p_seen is the quantity the screen showed: when the line holds another one by now, the change is refused (PO007, as for a receipt).
create or replace function inventory_po_set_line(p_order uuid, p_line bigint, p_qty integer, p_seen integer, p_by text) returns inventory_purchase_order language plpgsql as $$
declare
    o inventory_purchase_order;
    l inventory_purchase_order_line;
begin
    if p_qty is null or p_qty < 0 or p_qty > 1000000 then
        raise exception 'a quantity is a whole number from 1 to 1,000,000' using errcode = 'PO006';
    end if;
    select * into o from inventory_purchase_order where id = p_order for update;
    if not found then
        raise exception 'no such purchase order' using errcode = 'PO404';
    end if;
    if o.status <> 'draft' then
        raise exception 'only a draft order can be changed, this one is %', o.status using errcode = 'PO003';
    end if;
    select * into l from inventory_purchase_order_line where id = p_line and order_id = p_order for update;
    if not found then
        raise exception 'that line is no longer on this order' using errcode = 'PO007';
    end if;
    if p_seen is distinct from l.quantity_ordered then
        raise exception 'the quantity of % changed since this screen was read: look at it and change it again', coalesce(l.sku, l.description) using errcode = 'PO007';
    end if;
    if p_qty = l.quantity_ordered then
        return o;
    end if;
    if p_qty = 0 then
        if (select count(*) from inventory_purchase_order_line where order_id = p_order) = 1 then
            raise exception 'an order keeps at least one line: cancel the order instead' using errcode = 'PO003';
        end if;
        delete from inventory_purchase_order_line where id = p_line;
    else
        update inventory_purchase_order_line set quantity_ordered = p_qty where id = p_line;
    end if;
    insert into inventory_po_event (tenant_id, order_id, kind, detail, by_whom)
        values (o.tenant_id, o.id, 'line', jsonb_build_object('line_id', p_line, 'sku', l.sku, 'from', l.quantity_ordered, 'to', p_qty), p_by);
    update inventory_purchase_order set updated_at = now() where id = p_order returning * into o;
    return o;
end
$$;
