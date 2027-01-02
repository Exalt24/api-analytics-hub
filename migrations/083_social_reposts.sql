-- A post made to take the place of one that did not go out says which one. The old post then stops asking to be posted again, and the same press
-- from a second screen is answered with the post already made instead of making another.
alter table social_post add column if not exists replaces uuid references social_post (id) on delete set null;
create unique index if not exists idx_social_post_replaces on social_post (tenant_id, replaces) where replaces is not null;
