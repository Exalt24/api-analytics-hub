# SQL Server copy of the Power BI model

The Power BI report in `powerbi/` reads four CSV files. This folder puts the same data in SQL Server 2022 and rebuilds the report figures as T-SQL: typed tables with keys and checks, a load procedure that holds bad rows back, a daily table the reports read, report views and a list of data checks. A checker compares every view with the figures worked out from the CSV files, the same 56 the DAX measures are held to.

## Run it

```
python sqlserver/check_sqlserver.py            # start SQL Server in Docker, load, refresh, compare
python sqlserver/check_sqlserver.py --break    # change one day, the comparison has to fail, reload, it has to pass again
python sqlserver/check_sqlserver.py --dirty    # stage seven bad rows, every one has to be held back with its reason
python sqlserver/check_sqlserver.py --checks   # the data checks list
python sqlserver/check_sqlserver.py --stop     # remove the container
```

The container is the SQL Server 2022 Linux image on 127.0.0.1 with a throwaway lab password; `sqlcmd` runs inside it, so nothing is installed on the host. The three SQL files run in order and can be run again.

| File | What it holds |
|---|---|
| `01_schema.sql` | four text staging tables, five typed tables with primary keys, foreign keys and check constraints, a quarantine table and a run log |
| `02_load.sql` | `etl.usp_load_all`: staging text to typed rows, an upsert for each table, a restated day overwrites, a bad row goes to `dq.quarantine` with its reason, the date table is filled |
| `03_reports.sql` | `rpt.usp_refresh_daily_mart` (rebuilds a table in one transaction), the report views (`vw_monthly` with `LAG`, `vw_totals`, `vw_last_day` with window functions, `vw_overclaim`, `vw_missing_days`, `vw_sync_health`) and `dq.vw_checks` |

## What the load holds back

A row is kept out of `dbo.snapshot` and written to `dq.quarantine` with the reason when its date is not a date, its source id is not a guid, its value is not a whole number, its source or metric is unknown, a money figure has no currency, or the same day, source and metric appears twice in the file. A second load of the same file adds nothing to the quarantine (a hash of the row is unique).

## Checked

`python sqlserver/check_sqlserver.py` on SQL Server 2022 (Developer, Docker, Linux): 56 of 56 comparisons match (row counts of five tables, 15 totals, four figures for each of six months, the trailing average and month to date, the three overclaim days and amounts, the missing days and the partial run per source). `--break` adds one dollar to one day's net sales in the table: six comparisons fail, a reload restores the day and all 56 match again, the same six the Power BI check reports for the same change. `--dirty` stages the real file plus seven bad rows: the snapshot table stays at 2,568 rows and all seven reasons appear in the quarantine table. `tests/test_sqlserver_slice.py` runs without a database (staging columns against the CSV headers, every view the checker reads exists, the comparison can fail) and runs the live check when `AHUB_MSSQL_LIVE=1`.

## Limits

Sample figures only, one machine, SQL Server 2022 on Linux in a container. No SQL Server Agent job, SSRS or SSIS, no Power BI connection to this database (the report still reads the CSV files; the model would point its Power Query at these views instead), and the load is a bulk insert of CSV files, not a connection to a source system.
