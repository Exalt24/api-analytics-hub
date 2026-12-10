-- LIFESPAN: permanent (the reporting layer: a refreshed daily table, the report views Power BI or a person reads, and the data checks; safe to run again)
USE AnalyticsHub;
GO
-- A custom table the reports read, rebuilt by a procedure in one transaction (a failed refresh leaves yesterday's table in place).
IF OBJECT_ID(N'rpt.daily_mart', N'U') IS NULL CREATE TABLE rpt.daily_mart (
    d date NOT NULL CONSTRAINT pk_daily_mart PRIMARY KEY,
    month_key char(7) NOT NULL,
    gross bigint NOT NULL, refunds bigint NOT NULL, net bigint NOT NULL, orders bigint NOT NULL,
    ad_spend bigint NOT NULL, ad_purchase_value bigint NOT NULL, sessions bigint NOT NULL,
    refreshed_at datetime2 NOT NULL CONSTRAINT df_daily_mart_refreshed DEFAULT SYSUTCDATETIME());
GO
CREATE OR ALTER PROCEDURE rpt.usp_refresh_daily_mart AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @t0 datetime2 = SYSUTCDATETIME(), @n int;
    BEGIN TRANSACTION;
    DELETE FROM rpt.daily_mart;
    INSERT rpt.daily_mart (d, month_key, gross, refunds, net, orders, ad_spend, ad_purchase_value, sessions)
    SELECT dd.d, dd.month_key,
           ISNULL(p.gross, 0), ISNULL(p.refunds, 0), ISNULL(p.net, 0), ISNULL(p.orders, 0),
           ISNULL(p.ad_spend, 0), ISNULL(p.ad_purchase_value, 0), ISNULL(p.sessions, 0)
    FROM dbo.dim_date AS dd
    LEFT JOIN (SELECT observed_on,
                      SUM(CASE WHEN metric_key = 'gross_sales' THEN value END) AS gross,
                      SUM(CASE WHEN metric_key = 'refunds' THEN value END) AS refunds,
                      SUM(CASE WHEN metric_key = 'net_sales' THEN value END) AS net,
                      SUM(CASE WHEN metric_key = 'orders' THEN value END) AS orders,
                      SUM(CASE WHEN metric_key = 'ad_spend' THEN value END) AS ad_spend,
                      SUM(CASE WHEN metric_key = 'ad_purchase_value' THEN value END) AS ad_purchase_value,
                      SUM(CASE WHEN metric_key = 'sessions' THEN value END) AS sessions
               FROM dbo.snapshot GROUP BY observed_on) AS p ON p.observed_on = dd.d;
    SET @n = @@ROWCOUNT;
    INSERT etl.run_log (step, started_at, finished_at, rows_in, rows_ok, rows_quarantined) VALUES ('daily_mart', @t0, SYSUTCDATETIME(), @n, @n, 0);
    COMMIT TRANSACTION;
END;
GO

-- Month by month, with the change on the month before (blank for the first month, and blank when the month before had nothing).
CREATE OR ALTER VIEW rpt.vw_monthly AS
SELECT month_key, net, orders, ad_spend, prev_net,
       CASE WHEN prev_net IS NULL OR prev_net = 0 THEN NULL ELSE CAST(net - prev_net AS float) / prev_net END AS mom
FROM (SELECT month_key, SUM(net) AS net, SUM(orders) AS orders, SUM(ad_spend) AS ad_spend,
             LAG(SUM(net)) OVER (ORDER BY month_key) AS prev_net
      FROM rpt.daily_mart GROUP BY month_key) AS m;
GO
-- Days the ad account says it sold more than the store did.
CREATE OR ALTER VIEW rpt.vw_overclaim AS
SELECT d, ad_purchase_value - net AS over_cents FROM rpt.daily_mart WHERE ad_purchase_value > net AND net > 0;
GO
-- Days a source has no rows at all.
CREATE OR ALTER VIEW rpt.vw_missing_days AS
SELECT c.platform, dd.d FROM dbo.dim_date AS dd CROSS JOIN dbo.data_source AS c
WHERE NOT EXISTS (SELECT 1 FROM dbo.snapshot AS s WHERE s.connection_id = c.connection_id AND s.observed_on = dd.d);
GO
CREATE OR ALTER VIEW rpt.vw_sync_health AS
SELECT c.platform, COUNT(r.sync_run_id) AS runs, SUM(CASE WHEN r.status <> 'succeeded' THEN 1 ELSE 0 END) AS partial_or_failed
FROM dbo.data_source AS c LEFT JOIN dbo.sync_run AS r ON r.connection_id = c.connection_id GROUP BY c.platform;
GO
-- The headline figures, one row.
CREATE OR ALTER VIEW rpt.vw_totals AS
SELECT t.gross, t.refunds, t.net, t.orders, t.ad_spend, t.ad_purchase_value, t.sessions, t.orders_on_session_days,
       CAST(t.gross AS float) / NULLIF(t.orders, 0) AS aov_cents,
       CAST(t.refunds AS float) / NULLIF(t.gross, 0) AS refund_rate,
       CAST(t.ad_purchase_value AS float) / NULLIF(t.ad_spend, 0) AS roas,
       CAST(t.orders_on_session_days AS float) / NULLIF(t.sessions, 0) AS conversion,
       t.gross - t.refunds - t.net AS gap_cents,
       t.days_not_reconciling,
       (SELECT COUNT(*) FROM rpt.vw_overclaim) AS overclaim_days,
       (SELECT COUNT(*) FROM rpt.vw_missing_days) AS days_without,
       (SELECT SUM(partial_or_failed) FROM rpt.vw_sync_health) AS partial_runs,
       (SELECT COUNT(*) FROM dbo.snapshot) AS rows_snapshot, (SELECT COUNT(*) FROM dbo.metric) AS rows_metric,
       (SELECT COUNT(*) FROM dbo.data_source) AS rows_connection, (SELECT COUNT(*) FROM dbo.sync_run) AS rows_sync_run,
       (SELECT COUNT(*) FROM dbo.dim_date) AS rows_date
FROM (SELECT SUM(gross) AS gross, SUM(refunds) AS refunds, SUM(net) AS net, SUM(orders) AS orders, SUM(ad_spend) AS ad_spend,
             SUM(ad_purchase_value) AS ad_purchase_value, SUM(sessions) AS sessions,
             SUM(CASE WHEN sessions > 0 THEN orders END) AS orders_on_session_days,
             SUM(CASE WHEN gross - refunds <> net THEN 1 ELSE 0 END) AS days_not_reconciling
      FROM rpt.daily_mart) AS t;
GO
-- The last day with its seven day average and month to date, from window functions.
CREATE OR ALTER VIEW rpt.vw_last_day AS
SELECT TOP (1) d, SUM(net) OVER (ORDER BY d ROWS BETWEEN 6 PRECEDING AND CURRENT ROW) AS net_last7_cents,
       SUM(net) OVER (PARTITION BY month_key ORDER BY d) AS net_mtd_cents
FROM rpt.daily_mart ORDER BY d DESC;
GO
-- The data checks in one list: what to look at before the numbers are trusted.
CREATE OR ALTER VIEW dq.vw_checks AS
SELECT 'net sales equals gross minus refunds, every day' AS check_name,
       days_not_reconciling AS bad_count, CASE WHEN days_not_reconciling = 0 THEN 'OK' ELSE 'LOOK' END AS verdict FROM rpt.vw_totals
UNION ALL SELECT 'ad account claims more sales than the store made', overclaim_days, CASE WHEN overclaim_days = 0 THEN 'OK' ELSE 'LOOK' END FROM rpt.vw_totals
UNION ALL SELECT 'days a source sent nothing', days_without, CASE WHEN days_without = 0 THEN 'OK' ELSE 'LOOK' END FROM rpt.vw_totals
UNION ALL SELECT 'sync runs that were partial or failed', partial_runs, CASE WHEN partial_runs = 0 THEN 'OK' ELSE 'LOOK' END FROM rpt.vw_totals
UNION ALL SELECT 'rows held back by the load', (SELECT COUNT(*) FROM dq.quarantine), CASE WHEN (SELECT COUNT(*) FROM dq.quarantine) = 0 THEN 'OK' ELSE 'LOOK' END;
GO
