-- grain: one source (connection), metric, day and currency, exactly as the hub stores it. Money stays in integer cents with its currency beside it.
-- Left joins on purpose: an orphan row must stay visible so the relationships and not_null tests on it can fail, not be dropped by the join.
select
    s.connection_id,
    c.platform,
    c.display_name as source_name,
    s.metric_key,
    m.unit,
    m.kind,
    s.observed_on,
    s.value_numeric,
    s.currency,
    s.synced_at
from {{ source('hub', 'metric_snapshot') }} as s
left join {{ source('hub', 'platform_connection') }} as c on c.connection_id = s.connection_id
left join {{ source('hub', 'metric') }} as m on m.metric_key = s.metric_key
