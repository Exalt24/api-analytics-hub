# Aquatics mart: three businesses on one customer table

Built and tested on generated sample data. A deterministic, seeded generator writes the rows of an invented company with three lines of business (a children's swim school, lifeguard staffing and pool service) that share one customer table and one location table. A separate dbt project turns them into ten marts that answer the questions a director of a business like this asks, and a Power BI project reads those marts. Nothing here is a real company's data, and no real person's name is used anywhere: families, facilities and staff are `Family 0001`, `Facility 01`, `Staff 001`.

Moved here from the README so it stays short. The second half of the same work, onboarding a second company with no code change, is in [second-company-onboarding.md](second-company-onboarding.md).

## What is in the folder

| Path | What it holds |
|---|---|
| `analytics-engineering/aquatics/schema.py` | the 16 raw tables, their keys and the lists of allowed values |
| `analytics-engineering/aquatics/generate_aquatics.py` | the generator: a company file in, the rows out; `--check` compares them with `manifest.json` |
| `analytics-engineering/aquatics/companies/*.json` | one file per company: ids, locations, sizes, seed, dates (`harbor.json` has all three lines, `northshore.json` is lifeguard staffing only) |
| `analytics-engineering/aquatics/load.py` | loads one company's rows into `aq_raw`, replacing only that company's rows |
| `analytics-engineering/dbt_aquatics/` | the dbt project: 16 staging views, 10 marts, 121 tests, `mutation_check.py` |
| `analytics-engineering/aquatics/test_generator.py`, `test_powerbi_aquatics.py` | offline tests of the generator and of the Power BI files |
| `powerbi/aquatics/` | the Power BI project (model in TMDL, report in PBIR) and the CSV files it reads |

## The data

Every table carries `company_id`, and every id starts with the company's code (`HB-C0001`), so an id is unique across companies.

| Line | Tables |
|---|---|
| Shared | `companies`, `locations`, `customers` (a family, a facility, a property owner or a business), `pools`, `staff` |
| Swim school | `children`, `classes`, `class_sessions`, `enrolments`, `attendance`, `waitlist` |
| Lifeguard staffing | `certifications` (with issue and expiry dates), `shifts` (worked, no show or unfilled) |
| Pool service | `service_visits` (scheduled, repeat and emergency), `chemical_readings` |
| Billing | `invoices` for all three lines (paid, open or void) |

A child's record holds exactly four fields besides its key and company: a first name (`Child 0001`), a birth year, a level and a parent customer id. A test fails if a fifth field appears, if a name is not of the synthetic form, or if a mart carries a name column.

## The questions and the marts

| Question | Mart | Grain |
|---|---|---|
| Enrolment and retention by location and level | `fct_enrolment_retention` | location, level, term |
| Instructor coverage gaps | `fct_instructor_coverage_daily` | location, day |
| Guard coverage gaps | `fct_guard_coverage_daily` | pool, day |
| Certifications expiring in 30 days | `fct_certifications` (`cert_status` is `expired`, `expires_in_30_days`, `expires_in_31_to_90_days` or `valid`) | certification |
| Revenue by line and by month | `fct_revenue_monthly` | company, line, location, month |
| Service visits per technician | `fct_technician_monthly` (and `fct_service_visits` per visit) | technician, month |
| One customer across lines | `dim_customer` (`is_cross_sell`), `dim_location` | customer, location |

Measured answers for the sample company `harbor`, read through its own reader role (`aq_t_harbor`, see the other document):

```
certifications by status:   expired 8, expires_in_30_days 13, expires_in_31_to_90_days 9, valid 69
revenue by line (USD):      lifeguard_staffing 1,243,088   pool_service 264,065   swim_school 105,030
guard hours covered:        Harbor Desert 96.7%   Harbor Mountain 96.8%   Harbor North 95.6%   Harbor South 81.2%
pool days with a gap:       Harbor Desert 12   Harbor Mountain 38   Harbor North 71   Harbor South 267
visits per working day:     HB-T049 5.18   HB-T050 4.84   HB-T051 4.83
```

Retention is the share of a term's children who enrolled again the next term. The newest term has no next term, so its retention is empty, never zero.

## Run it

Needs the warehouse container and the dbt virtualenv of [analytics-engineering](../analytics-engineering/README.md) (a `postgres:17-alpine` container on port 5441, dbt in `analytics-engineering/dbt/.venv`).

```powershell
docker run -d --name ae-warehouse -e POSTGRES_USER=ae -e POSTGRES_PASSWORD=ae -e POSTGRES_DB=warehouse -p 127.0.0.1:5441:5432 postgres:17-alpine
python analytics-engineering/aquatics/generate_aquatics.py            # prints the row count of every table, per company
python analytics-engineering/aquatics/generate_aquatics.py --check    # "the rows match manifest.json"
analytics-engineering/dbt/.venv/Scripts/python.exe analytics-engineering/aquatics/onboard.py --config analytics-engineering/aquatics/companies/harbor.json
analytics-engineering/dbt/.venv/Scripts/python.exe analytics-engineering/aquatics/onboard.py --config analytics-engineering/aquatics/companies/northshore.json
```

Measured on this machine: the generator writes both companies in 0.3 seconds, and two runs match `manifest.json` byte for byte (the manifest holds a SHA-256 per table).

```
harbor:     companies 1, locations 4, customers 222, pools 87, children 242, staff 51, certifications 99, classes 252, class_sessions 1880,
            enrolments 722, attendance 5256, waitlist 90, shifts 5630, service_visits 4030, chemical_readings 4030, invoices 1682
northshore: companies 1, locations 3, customers 5, pools 7, children 0, staff 24, certifications 48, classes 0, class_sessions 0,
            enrolments 0, attendance 0, waitlist 0, shifts 4431, service_visits 0, chemical_readings 0, invoices 60
```

`dbt build` of the project (`onboard.py` runs it) gives `PASS=147 WARN=0 ERROR=0`: 10 mart tables, 16 staging views and 121 tests.

## What the 121 dbt tests check

Keys are unique and present, 25 foreign keys point at real rows, 15 columns hold only their allowed values, and 17 singular tests hold the business rules:

- every row has a company, and an id never appears under two companies
- a child record holds only the minimal fields, and every name is synthetic
- revenue by month equals the non void invoices; a staffing invoice equals the hours worked times the pool's rate; a pool service invoice equals its visits (a repeat visit is free, an emergency visit costs double); each swim enrolment has one invoice
- no shift is worked after the guard's lifeguard certification expired; coverage hours add up (required, worked and gap); the certification status follows the days left
- retention is a share of the children enrolled; attendance is a share; no class is over capacity; a repeat visit follows an earlier visit of the same pool

## Tests and mutants

| Command | Result |
|---|---|
| `dbt build` (inside `onboard.py`) | 121 tests pass |
| `python analytics-engineering/dbt_aquatics/mutation_check.py` | every dbt test has a mutant (a duplicated row, an empty key, a value outside its list, a made up foreign key, an invoice a cent off, a boundary moved by one day) and the named test turns red: 124 of 124 mutants caught, no test without one ([run record](test-runs/2026-12-13-aquatics-tests-and-mutants.txt)) |
| `python -m pytest analytics-engineering/aquatics/test_generator.py -q` | 37 tests, no database |
| `python analytics-engineering/aquatics/mutation_check.py --group offline` | 17 of 17 guard mutants caught |
| `python -m pytest analytics-engineering/aquatics/test_powerbi_aquatics.py -q` | 23 tests; the CSV figures are tied back to the generator's rows |

## Power BI

`powerbi/aquatics/` follows the style of `powerbi/AnalyticsHub`: a semantic model in TMDL (8 tables, 33 measures, 10 relationships, the data read from CSV files through a `DataFolder` parameter) and a report in PBIR with two pages (Leadership, and Staffing and service, 20 visuals). `python powerbi/aquatics/build_project.py --export harbor` writes the CSV files from the company's own reader views, so the report holds what that company may see. The model and report files are checked as text (every measure, column, relationship and visual field is looked up, and a broken copy is found each way it can break). They have not been opened in Power BI Desktop and there is no `.pbix` for this project, so what the DAX returns is not claimed.

## Limits

- Everything here is generated. One in four second certifications sits exactly on a boundary of the status rule (30 and 31 days left, 0 and -1, 90 and 91) on purpose, so a rule moved by a day changes an answer. The distributions (one certification in eight expiring within 30 days, a 3.5 percent no show rate, a weather cancellation rate of 1.5 percent) are choices written in `generate_aquatics.py`, not findings about any real business.
- The marts hold one row per grain as built; a company with several years of history would want incremental models (the repo has one example in `dbt_incremental`).
- The Power BI files are not opened in Desktop (above).


