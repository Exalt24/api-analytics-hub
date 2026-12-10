-- LIFESPAN: permanent (the load step: staging text to typed tables, bad rows to the quarantine table, the date table; safe to run again)
USE AnalyticsHub;
GO
CREATE OR ALTER PROCEDURE etl.usp_load_all AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @t0 datetime2 = SYSUTCDATETIME(), @in int, @ok int, @bad int;

    BEGIN TRANSACTION;

    -- A file saved on Windows ends each line with a carriage return, which bulk insert leaves on the last column.
    UPDATE stg.metric SET kind = REPLACE(kind, CHAR(13), N'');
    UPDATE stg.connection SET external_account = REPLACE(external_account, CHAR(13), N'');
    UPDATE stg.snapshot SET currency = REPLACE(currency, CHAR(13), N'');
    UPDATE stg.sync_run SET finished_at = REPLACE(finished_at, CHAR(13), N'');

    -- Reference tables: insert new keys, update changed labels, never delete.
    MERGE dbo.metric AS t
    USING (SELECT metric_key, label, unit, kind FROM stg.metric WHERE NULLIF(metric_key, N'') IS NOT NULL) AS s
        ON t.metric_key = s.metric_key
    WHEN MATCHED AND (t.label <> s.label OR t.unit <> s.unit OR t.kind <> s.kind) THEN UPDATE SET label = s.label, unit = s.unit, kind = s.kind
    WHEN NOT MATCHED THEN INSERT (metric_key, label, unit, kind) VALUES (s.metric_key, s.label, s.unit, s.kind);

    MERGE dbo.data_source AS t
    USING (SELECT TRY_CONVERT(uniqueidentifier, connection_id) AS connection_id, platform, display_name, external_account
           FROM stg.connection WHERE TRY_CONVERT(uniqueidentifier, connection_id) IS NOT NULL) AS s
        ON t.connection_id = s.connection_id
    WHEN MATCHED AND (t.platform <> s.platform OR t.display_name <> s.display_name OR t.external_account <> s.external_account)
        THEN UPDATE SET platform = s.platform, display_name = s.display_name, external_account = s.external_account
    WHEN NOT MATCHED THEN INSERT (connection_id, platform, display_name, external_account) VALUES (s.connection_id, s.platform, s.display_name, s.external_account);

    -- Snapshot rows: classify every staged row once, in a temporary table.
    SELECT IDENTITY(int, 1, 1) AS rid,
           TRY_CONVERT(date, s.observed_on, 23) AS d,
           TRY_CONVERT(uniqueidentifier, s.connection_id) AS c,
           s.metric_key,
           TRY_CONVERT(bigint, s.value) AS v,
           NULLIF(s.currency, N'') AS currency,
           CONCAT_WS(N',', s.observed_on, s.connection_id, s.metric_key, s.value, s.currency) AS raw_row,
           CAST(NULL AS varchar(80)) AS reason,
           CAST(0 AS int) AS rn
    INTO #k
    FROM stg.snapshot AS s;

    UPDATE k SET reason = CASE
            WHEN k.d IS NULL THEN 'date is not yyyy-mm-dd'
            WHEN k.c IS NULL THEN 'connection id is not a guid'
            WHEN k.v IS NULL THEN 'value is not a whole number'
            WHEN NOT EXISTS (SELECT 1 FROM dbo.data_source AS x WHERE x.connection_id = k.c) THEN 'unknown connection'
            WHEN NOT EXISTS (SELECT 1 FROM dbo.metric AS m WHERE m.metric_key = k.metric_key) THEN 'unknown metric'
            WHEN k.currency IS NOT NULL AND k.currency <> UPPER(k.currency) THEN 'currency is not upper case'
            WHEN k.currency IS NULL AND EXISTS (SELECT 1 FROM dbo.metric AS m WHERE m.metric_key = k.metric_key AND m.unit = 'minor_currency') THEN 'money without a currency'
        END
    FROM #k AS k;

    UPDATE k SET rn = r.rn FROM #k AS k
    JOIN (SELECT rid, ROW_NUMBER() OVER (PARTITION BY d, c, metric_key ORDER BY rid) AS rn FROM #k WHERE reason IS NULL) AS r ON r.rid = k.rid;

    SELECT @in = COUNT(*) FROM #k;

    INSERT dq.quarantine (source_table, reason, raw_row, row_hash)
    SELECT 'snapshot', COALESCE(k.reason, 'duplicate key in the file'), LEFT(k.raw_row, 1000), HASHBYTES('SHA2_256', CONCAT(N'snapshot|', k.raw_row))
    FROM #k AS k
    WHERE (k.reason IS NOT NULL OR k.rn > 1)
      AND NOT EXISTS (SELECT 1 FROM dq.quarantine AS q WHERE q.row_hash = HASHBYTES('SHA2_256', CONCAT(N'snapshot|', k.raw_row)));
    SELECT @bad = COUNT(*) FROM #k WHERE reason IS NOT NULL OR rn > 1;

    -- Good rows: a changed value overwrites (a restated day), an unchanged one is left alone.
    MERGE dbo.snapshot AS t
    USING (SELECT d, c, metric_key, v, currency FROM #k WHERE reason IS NULL AND rn = 1) AS s
        ON t.connection_id = s.c AND t.metric_key = s.metric_key AND t.observed_on = s.d
    WHEN MATCHED AND (t.value <> s.v OR ISNULL(t.currency, '') <> ISNULL(s.currency, '')) THEN UPDATE SET value = s.v, currency = s.currency
    WHEN NOT MATCHED THEN INSERT (observed_on, connection_id, metric_key, value, currency) VALUES (s.d, s.c, s.metric_key, s.v, s.currency);
    SET @ok = @in - @bad;
    INSERT etl.run_log (step, started_at, finished_at, rows_in, rows_ok, rows_quarantined) VALUES ('snapshot', @t0, SYSUTCDATETIME(), @in, @ok, @bad);

    -- Sync runs.
    MERGE dbo.sync_run AS t
    USING (SELECT TRY_CONVERT(uniqueidentifier, connection_id) AS c, trigger_kind, TRY_CONVERT(date, window_start, 23) AS ws, TRY_CONVERT(date, window_end, 23) AS we,
                  status, TRY_CONVERT(int, rows_written) AS rw, NULLIF(error_code, N'') AS ec,
                  TRY_CONVERT(datetimeoffset, started_at) AS sa, TRY_CONVERT(datetimeoffset, NULLIF(finished_at, N'')) AS fa
           FROM stg.sync_run) AS s
        ON t.connection_id = s.c AND t.window_start = s.ws AND t.window_end = s.we AND t.started_at = s.sa
    WHEN MATCHED AND (t.status <> s.status OR t.rows_written <> s.rw OR ISNULL(t.error_code, '') <> ISNULL(s.ec, '')) THEN UPDATE SET status = s.status, rows_written = s.rw, error_code = s.ec, finished_at = s.fa
    WHEN NOT MATCHED THEN INSERT (connection_id, trigger_kind, window_start, window_end, status, rows_written, error_code, started_at, finished_at)
        VALUES (s.c, s.trigger_kind, s.ws, s.we, s.status, s.rw, s.ec, s.sa, s.fa);

    -- One row per calendar day from the first to the last day that has data, so a day with no rows is still a row to report on.
    ;WITH span AS (SELECT MIN(observed_on) AS lo, MAX(observed_on) AS hi FROM dbo.snapshot),
    days AS (SELECT lo AS d, hi FROM span UNION ALL SELECT DATEADD(day, 1, d), hi FROM days WHERE d < hi)
    INSERT dbo.dim_date (d, month_key)
    SELECT d, CONVERT(char(7), d, 23) FROM days WHERE NOT EXISTS (SELECT 1 FROM dbo.dim_date AS x WHERE x.d = days.d) OPTION (MAXRECURSION 0);

    COMMIT TRANSACTION;
END;
GO
