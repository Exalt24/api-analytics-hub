-- every table of the raw schema must name its company on every row: a row with no company is visible to no tenant and to nobody's totals
{% set tables = ['companies', 'locations', 'customers', 'pools', 'children', 'staff', 'certifications', 'classes', 'class_sessions', 'enrolments', 'attendance', 'waitlist', 'shifts', 'service_visits', 'chemical_readings', 'invoices'] %}
{% for t in tables %}
select '{{ t }}' as table_name, count(*) as rows_without_company from {{ ref('stg_aq__' ~ t) }} where company_id is null having count(*) > 0
{% if not loop.last %}union all{% endif %}
{% endfor %}
