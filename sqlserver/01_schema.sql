-- LIFESPAN: permanent (the SQL Server copy of the Power BI sample model: tables, keys and checks; safe to run again)
-- The same four CSV files the Power BI report reads (powerbi/data/) land in staging tables as plain text, then move into typed tables with keys and checks.
IF DB_ID(N'AnalyticsHub') IS NULL CREATE DATABASE AnalyticsHub;
GO
USE AnalyticsHub;
GO
IF SCHEMA_ID(N'stg') IS NULL EXEC(N'CREATE SCHEMA stg');
GO
IF SCHEMA_ID(N'etl') IS NULL EXEC(N'CREATE SCHEMA etl');
GO
IF SCHEMA_ID(N'dq') IS NULL EXEC(N'CREATE SCHEMA dq');
GO
IF SCHEMA_ID(N'rpt') IS NULL EXEC(N'CREATE SCHEMA rpt');
GO

-- Staging: every column is text, so a bad value cannot stop the load; the load procedure sorts good rows from bad ones.
IF OBJECT_ID(N'stg.metric', N'U') IS NULL CREATE TABLE stg.metric (metric_key nvarchar(200), label nvarchar(200), unit nvarchar(200), kind nvarchar(200));
IF OBJECT_ID(N'stg.connection', N'U') IS NULL CREATE TABLE stg.connection (connection_id nvarchar(200), platform nvarchar(200), display_name nvarchar(200), external_account nvarchar(200));
IF OBJECT_ID(N'stg.snapshot', N'U') IS NULL CREATE TABLE stg.snapshot (observed_on nvarchar(200), connection_id nvarchar(200), metric_key nvarchar(200), value nvarchar(200), currency nvarchar(200));
IF OBJECT_ID(N'stg.sync_run', N'U') IS NULL CREATE TABLE stg.sync_run (connection_id nvarchar(200), trigger_kind nvarchar(200), window_start nvarchar(200), window_end nvarchar(200),
    status nvarchar(200), rows_written nvarchar(200), error_code nvarchar(200), started_at nvarchar(200), finished_at nvarchar(200));
GO

-- Typed tables. Money is whole cents, one row per source, metric and day.
IF OBJECT_ID(N'dbo.metric', N'U') IS NULL CREATE TABLE dbo.metric (
    metric_key varchar(40) NOT NULL CONSTRAINT pk_metric PRIMARY KEY,
    label nvarchar(80) NOT NULL,
    unit varchar(20) NOT NULL CONSTRAINT ck_metric_unit CHECK (unit IN ('count', 'minor_currency')),
    kind varchar(10) NOT NULL CONSTRAINT ck_metric_kind CHECK (kind IN ('delta', 'gauge')));
IF OBJECT_ID(N'dbo.data_source', N'U') IS NULL CREATE TABLE dbo.data_source (
    connection_id uniqueidentifier NOT NULL CONSTRAINT pk_data_source PRIMARY KEY,
    platform varchar(20) NOT NULL CONSTRAINT uq_data_source_platform UNIQUE,
    display_name nvarchar(80) NOT NULL,
    external_account varchar(80) NOT NULL);
IF OBJECT_ID(N'dbo.snapshot', N'U') IS NULL CREATE TABLE dbo.snapshot (
    observed_on date NOT NULL,
    connection_id uniqueidentifier NOT NULL CONSTRAINT fk_snapshot_connection FOREIGN KEY REFERENCES dbo.data_source (connection_id),
    metric_key varchar(40) NOT NULL CONSTRAINT fk_snapshot_metric FOREIGN KEY REFERENCES dbo.metric (metric_key),
    value bigint NOT NULL,
    currency char(3) NULL CONSTRAINT ck_snapshot_currency CHECK (currency IS NULL OR currency = UPPER(currency)),
    CONSTRAINT pk_snapshot PRIMARY KEY (connection_id, metric_key, observed_on));
IF OBJECT_ID(N'dbo.sync_run', N'U') IS NULL CREATE TABLE dbo.sync_run (
    sync_run_id int IDENTITY(1, 1) NOT NULL CONSTRAINT pk_sync_run PRIMARY KEY,
    connection_id uniqueidentifier NOT NULL CONSTRAINT fk_sync_run_connection FOREIGN KEY REFERENCES dbo.data_source (connection_id),
    trigger_kind varchar(20) NOT NULL,
    window_start date NOT NULL,
    window_end date NOT NULL,
    status varchar(12) NOT NULL CONSTRAINT ck_sync_run_status CHECK (status IN ('succeeded', 'partial', 'failed')),
    rows_written int NOT NULL CONSTRAINT ck_sync_run_rows CHECK (rows_written >= 0),
    error_code varchar(40) NULL,
    started_at datetimeoffset NOT NULL,
    finished_at datetimeoffset NULL,
    CONSTRAINT ck_sync_run_window CHECK (window_end >= window_start),
    CONSTRAINT uq_sync_run UNIQUE (connection_id, window_start, window_end, started_at));
IF OBJECT_ID(N'dbo.dim_date', N'U') IS NULL CREATE TABLE dbo.dim_date (d date NOT NULL CONSTRAINT pk_dim_date PRIMARY KEY, month_key char(7) NOT NULL);
GO

-- A rejected row is kept with the reason, never dropped. The hash makes a second load of the same file add nothing.
IF OBJECT_ID(N'dq.quarantine', N'U') IS NULL CREATE TABLE dq.quarantine (
    quarantine_id int IDENTITY(1, 1) NOT NULL CONSTRAINT pk_quarantine PRIMARY KEY,
    first_seen_at datetime2 NOT NULL CONSTRAINT df_quarantine_seen DEFAULT SYSUTCDATETIME(),
    source_table varchar(30) NOT NULL,
    reason varchar(80) NOT NULL,
    raw_row nvarchar(1000) NOT NULL,
    row_hash varbinary(32) NOT NULL CONSTRAINT uq_quarantine_hash UNIQUE);
IF OBJECT_ID(N'etl.run_log', N'U') IS NULL CREATE TABLE etl.run_log (
    run_id int IDENTITY(1, 1) NOT NULL CONSTRAINT pk_run_log PRIMARY KEY,
    step varchar(40) NOT NULL,
    started_at datetime2 NOT NULL,
    finished_at datetime2 NOT NULL,
    rows_in int NOT NULL,
    rows_ok int NOT NULL,
    rows_quarantined int NOT NULL);
GO
