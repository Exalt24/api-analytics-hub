-- A sign-in the network has ended (a revoked refresh token, a deleted app password) is said on the account until it is connected again or a post gets
-- through (app/social/service.py). The grants of 052 are on the table, so they cover the new column.
--
-- Safe to run twice.

alter table social_account add column if not exists problem text not null default '';
