-- What a person needs to answer a waiting comment: who wrote it, when, where it is, on which post, and whether it sits inside a reply thread.
alter table page_comment add column if not exists parent_id text;
alter table page_comment add column if not exists author text;
alter table page_comment add column if not exists written_at text;
alter table page_comment add column if not exists permalink text;
alter table page_comment add column if not exists post_message text;
