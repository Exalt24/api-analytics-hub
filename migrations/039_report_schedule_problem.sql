-- What kept the last monthly email from going out, or what it had to leave out, in words the Reports page can show. Written by scripts/send_monthly_reports.py, cleared by a
-- send that has nothing to report.
--
-- Safe to run twice. Needs 036.

alter table report_schedule add column if not exists problem_month text;
alter table report_schedule add column if not exists problem text;
