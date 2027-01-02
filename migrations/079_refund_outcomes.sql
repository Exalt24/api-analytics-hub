-- 079: a card or bank refund is recorded before the provider is asked (so a lost answer cannot refund twice), and one the provider later rejects is undone.
alter table billing_invoice_refund add column if not exists failed_at timestamptz;
-- set when a charge.refunded total shows that a refund with no answer did happen
alter table billing_invoice_refund add column if not exists answered_at timestamptz;

drop policy if exists billing_invoice_refund_update on billing_invoice_refund;
create policy billing_invoice_refund_update on billing_invoice_refund for update
    using (tenant_id = portal_tenant() and portal_allows('invoices', 'refund', clinic_id)) with check (tenant_id = portal_tenant() and portal_allows('invoices', 'refund', clinic_id));
grant update (provider_refund_id, failed_at, answered_at) on billing_invoice_refund to app_request;

-- a failed refund is something a person is told about
alter table billing_notification drop constraint if exists billing_notification_kind_check;
alter table billing_notification add constraint billing_notification_kind_check check (kind in ('payment_failed', 'subscription_past_due', 'subscription_canceled', 'refund_held', 'dispute_opened', 'dispute_lost', 'dead_letter', 'rep_payout_problem', 'refund_failed'));

-- a commission taken back for a refund that then failed is given again
alter table commission drop constraint if exists commission_kind_check;
alter table commission add constraint commission_kind_check check (kind in ('accrual', 'reversal', 'restore'));
alter table commission drop constraint if exists accrual_is_positive_reversal_is_negative;
alter table commission add constraint accrual_is_positive_reversal_is_negative check ((kind in ('accrual', 'restore') and amount_minor >= 0) or (kind = 'reversal' and amount_minor < 0));
alter table commission drop constraint if exists ref_matches_kind;
alter table commission add constraint ref_matches_kind check ((kind = 'accrual' and ref = 'accrual') or (kind = 'reversal' and ref like 'refund:%') or (kind = 'restore' and ref like 'restore:%'));
drop policy if exists commission_insert on commission;
create policy commission_insert on commission for insert
    with check (tenant_id = portal_tenant() and portal_allows('commissions', case when kind = 'accrual' then 'create' else 'refund' end, clinic_id, rep_user_id));

create or replace function billing_invoice_guard() returns trigger language plpgsql as $$
declare
    v_action text;
    v_sum    bigint;
begin
    if tg_op = 'DELETE' then
        raise exception 'an invoice is never deleted, it is voided' using errcode = 'restrict_violation';
    end if;
    if (new.id, new.tenant_id, new.clinic_id, new.number, new.currency, new.idempotency_key, new.request_hash, new.created_by, new.created_at)
       is distinct from (old.id, old.tenant_id, old.clinic_id, old.number, old.currency, old.idempotency_key, old.request_hash, old.created_by, old.created_at) then
        raise exception 'invoice % is frozen except for its status, payment and refunded total', old.id using errcode = 'restrict_violation';
    end if;
    if new.status <> old.status then
        select t.action into v_action from billing_invoice_transition t where t.from_status = old.status and t.to_status = new.status;
        if v_action is null then
            raise exception 'invoice % cannot move from % to %', old.id, old.status, new.status using errcode = 'restrict_violation';
        end if;
        if not portal_allows('invoices', v_action, new.clinic_id) then
            raise exception 'the asking role may not % invoice %', v_action, old.id using errcode = 'insufficient_privilege';
        end if;
        if old.status = 'draft' and new.status = 'open' then
            select coalesce(sum(amount_minor), 0) into v_sum from billing_invoice_line where invoice_id = old.id;
            if v_sum <= 0 or new.total_minor <> v_sum then
                raise exception 'invoice % has lines worth %, so its total cannot be %', old.id, v_sum, new.total_minor using errcode = 'check_violation';
            end if;
        elsif new.total_minor <> old.total_minor then
            raise exception 'the total of invoice % cannot change after it is finalized', old.id using errcode = 'restrict_violation';
        end if;
    else
        if new.total_minor <> old.total_minor then
            raise exception 'the total of invoice % cannot change after it is finalized', old.id using errcode = 'restrict_violation';
        end if;
        if new.refunded_minor <> old.refunded_minor then
            -- it grows as money goes back, and shrinks only by what the provider has since said did not go back
            if old.status <> 'paid' or old.refunded_minor - new.refunded_minor >
                    coalesce((select sum(r.amount_minor) from billing_invoice_refund r where r.invoice_id = old.id and r.failed_at is not null and r.method <> 'wallet'), 0) then
                raise exception 'invoice %: a refunded total shrinks only by a refund that failed, and changes only on a paid invoice', old.id using errcode = 'restrict_violation';
            end if;
            if not portal_allows('invoices', 'refund', new.clinic_id) then
                raise exception 'the asking role may not refund invoice %', old.id using errcode = 'insufficient_privilege';
            end if;
        elsif (new.payment_id, new.pay_method) is distinct from (old.payment_id, old.pay_method) then
            if old.status <> 'open' or not portal_allows('invoices', 'settle', new.clinic_id) then
                raise exception 'a payment is attached to an open invoice by a role that may settle it' using errcode = 'insufficient_privilege';
            end if;
        end if;
    end if;
    return new;
end;
$$;

-- a reversal and its restore can be written in one transaction: each row keeps the moment it was written, so they list in the order they happened
alter table commission alter column created_at set default clock_timestamp();
