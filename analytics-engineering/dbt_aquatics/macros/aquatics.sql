{#- a ratio that is null, not an error, when the denominator is zero; Postgres needs numeric so the division is not integer division -#}
{% macro aq_safe_divide(a, b) %}{{ return(adapter.dispatch('aq_safe_divide', 'analytics_hub_aquatics')(a, b)) }}{% endmacro %}
{% macro default__aq_safe_divide(a, b) %}(case when ({{ b }}) = 0 then null else cast({{ a }} as numeric) / ({{ b }}) end){% endmacro %}
{% macro bigquery__aq_safe_divide(a, b) %}safe_divide(cast({{ a }} as numeric), ({{ b }})){% endmacro %}
