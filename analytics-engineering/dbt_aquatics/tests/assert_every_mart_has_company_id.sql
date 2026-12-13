-- no mart may have a table without a company_id column: the per company views are `where company_id = ...`, and a mart without the column would be readable by nobody or, worse, by everybody
select t.table_name
from information_schema.tables as t
where t.table_schema = '{{ ref('dim_location').schema }}'
  and not exists (
    select 1 from information_schema.columns as c
    where c.table_schema = t.table_schema and c.table_name = t.table_name and c.column_name = 'company_id'
  )
