-- The day the shop made the variant. The plan does not count the days before it: a product added last week did not sell nothing for the three weeks before. NULL until the stock is read again.
alter table inventory_variant add column if not exists listed_on date;
