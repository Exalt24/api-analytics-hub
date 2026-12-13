-- a child's name and birth year stay in the raw table and the staging view: no mart may carry a column that could name a child
select table_name, column_name
from information_schema.columns
where table_schema = '{{ ref('dim_location').schema }}'
  and column_name in ('first_name', 'last_name', 'child_name', 'birth_year', 'date_of_birth', 'birth_date')
