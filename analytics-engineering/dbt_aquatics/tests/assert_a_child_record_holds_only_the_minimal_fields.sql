-- a child's record holds a first name, a birth year, a level and the parent's id, and nothing else: any other column of the raw children table fails this test
select column_name
from information_schema.columns
where table_schema = '{{ source('aquatics', 'children').schema }}'
  and table_name = 'children'
  and column_name not in ('company_id', 'child_id', 'first_name', 'birth_year', 'level', 'parent_customer_id')
