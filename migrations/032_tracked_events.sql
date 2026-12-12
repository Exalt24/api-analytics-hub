-- First party event tracking: the table the browser SDK's events land in, and the write only key role that sends them.
--
-- A site embeds sdk/dist/hub-events.js with a write key. The key is an ordinary api_key row with the new role 'collector', which may send events and read nothing (app/api/auth.py). Because a
-- write key sits in page source, the only thing it can do is add rows to its own tenant's table.
--
--   event_id      made by the SDK (random, 16 to 64 characters). With tenant_id it is the primary key, so a batch sent twice after a lost answer writes each event once.
--   name          snake_case, at most 64 characters (page_view, signup, purchase). The shape is checked here as well as in app/events/model.py.
--   anonymous_id  the browser's random id, kept only after consent. user_id arrives later with identify() and is how anonymous and known events are joined (app/events/analysis.py).
--   occurred_at   the browser's clock, checked at ingest against received_at (not more than five minutes ahead, not older than 30 days).
--   page_path     the path only. The SDK never sends a query string or a fragment, and the server cuts one off if one arrives.
--   source, medium, campaign, click_id_kind, click_id   the touch the event carries: utm values and an ad click id (gclid, fbclid, ttclid, msclkid), read from the landing URL by the SDK.
--   channel       worked out at ingest from those values (app/events/model.py classify_channel), stored so a report never has to guess it again.
--   value_minor   money in minor units with its currency beside it, like every other money figure in the hub (a purchase event carries one).
--   props         up to 20 scalar properties. A key that looks like personal data (email, phone, password, card, ...) is refused at ingest, not stored.
--
-- Row level security is enabled and forced, like every tenant table, and the request role gets only the grants it needs. Safe to run twice.

alter table api_key drop constraint if exists api_key_role_check;
alter table api_key add constraint api_key_role_check check (role in ('viewer', 'operator', 'admin', 'collector'));

create table if not exists tracked_event (
    tenant_id     uuid        not null references tenant (id) on delete cascade,
    event_id      text        not null check (char_length(event_id) between 16 and 64),
    name          text        not null check (name ~ '^[a-z][a-z0-9_]{0,63}$'),
    anonymous_id  text        not null check (char_length(anonymous_id) between 8 and 64),
    user_id       text        check (user_id is null or char_length(user_id) between 1 and 128),
    occurred_at   timestamptz not null,
    received_at   timestamptz not null default now(),
    page_path     text        check (page_path is null or char_length(page_path) <= 512),
    channel       text        not null check (channel in ('paid_search', 'paid_social', 'email', 'organic_social', 'organic_search', 'referral', 'direct', 'other')),
    source        text        check (source is null or char_length(source) <= 100),
    medium        text        check (medium is null or char_length(medium) <= 100),
    campaign      text        check (campaign is null or char_length(campaign) <= 200),
    click_id_kind text        check (click_id_kind is null or click_id_kind in ('gclid', 'fbclid', 'ttclid', 'msclkid')),
    click_id      text        check (click_id is null or char_length(click_id) <= 200),
    value_minor   bigint      check (value_minor is null or value_minor >= 0),
    currency      char(3)     check (currency is null or currency ~ '^[A-Z]{3}$'),
    props         jsonb       not null default '{}'::jsonb check (jsonb_typeof(props) = 'object'),
    primary key (tenant_id, event_id),
    -- money always carries its currency, and a currency never floats without money
    constraint tracked_event_currency_iff_value check ((value_minor is null) = (currency is null)),
    constraint tracked_event_click_pair check ((click_id is null) = (click_id_kind is null))
);

create index if not exists idx_tracked_event_person on tracked_event (tenant_id, anonymous_id, occurred_at);
create index if not exists idx_tracked_event_name on tracked_event (tenant_id, name, occurred_at);

alter table tracked_event enable row level security;
alter table tracked_event force row level security;

drop policy if exists tracked_event_by_tenant on tracked_event;
create policy tracked_event_by_tenant on tracked_event
    using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
    with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);

-- Events are only ever added and read: no update and no delete for the request role. Erasing a person's events is an owner level statement; there is no retention job yet.
grant select, insert on tracked_event to app_request;
