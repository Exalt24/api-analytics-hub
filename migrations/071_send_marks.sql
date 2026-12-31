-- A report marked as being handed to the mail server, so a job stopped in between does not send it twice (app/report/schedule.py), and the shop's own
-- number of an order, so a refund can be shown by the name an earlier message of that order carried (app/api/shopify_webhook.py).
alter table if exists report_run add column if not exists sending_at timestamptz;
alter table if exists shopify_delivery add column if not exists shop_id text;
