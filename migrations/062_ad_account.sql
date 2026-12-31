-- An ad plan and an ad write belong to the ad account they were made for, so that connecting another account does not show one account's figures as the other's.
alter table ad_plan add column if not exists account text;
alter table ad_write add column if not exists account text;

-- what is held is taken to be of the account connected now; row security is lifted for the owner while it is filled in
alter table ad_plan no force row level security;
alter table ad_write no force row level security;
alter table tool_connection no force row level security;
update ad_plan p set account = t.account from tool_connection t where t.tenant_id = p.tenant_id and t.tool = 'meta_ads' and p.account is null;
update ad_write w set account = t.account from tool_connection t where t.tenant_id = w.tenant_id and t.tool = 'meta_ads' and w.account is null;
alter table ad_plan force row level security;
alter table ad_write force row level security;
alter table tool_connection force row level security;
