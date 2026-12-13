# Onboarding a second company from its config file

Built and tested on generated sample data. The hub is multi-tenant; this scenario shows that a second company (a lifeguard staffing business, `northshore`) is added from one JSON file, with no change to any source file, and that the first company (`harbor`, all three lines of the aquatics business from [aquatics-mart.md](aquatics-mart.md)) is untouched by it: the same row counts, the same checksums, and no way for either company's reader to see the other's rows.

The run record with the full output is [test-runs/2026-12-13-second-company-onboarding.txt](test-runs/2026-12-13-second-company-onboarding.txt).

## What "from config alone" means here

`analytics-engineering/aquatics/companies/northshore.json` is the whole input: the company id and code, a seed, the dates, the lines of business, the locations, the sizes and the hub block (the tenant slug and one QuickBooks account number). `onboard.py` then does the same steps it did for the first company, and no step names a company:

1. checks the file (a bad id, a location id of another company, a history shorter than two terms or a negative size is refused before anything is touched);
2. generates the company's rows from the seed;
3. replaces that company's rows, and only that company's, in the shared raw tables (`aq_raw`);
4. runs `dbt build` of `dbt_aquatics` (16 views, 10 marts and 121 tests);
5. rebuilds, for every company, a schema of views `aq_t_<company>` that filters each mart to that company, and a login-less reader role `aq_t_<company>_reader` that holds rights on that schema only (dbt drops and recreates the mart tables on each build, which drops the views, so they are rebuilt each time);
6. with `--hub-dsn`, onboards the hub side: a tenant, an encrypted QuickBooks connection (AES-256-GCM, bound to the tenant and the connection), a sync schedule and one sync through the hub's own `SyncRunner` against a stand-in QuickBooks server that serves the company's invoices.

## Commands and measured output

Needs Docker, the repo's virtualenv (`pip install -r requirements.txt`) and the dbt virtualenv of [analytics-engineering](../analytics-engineering/README.md). In PowerShell, from the repo root:

```powershell
docker run -d --name ae-warehouse -e POSTGRES_USER=ae -e POSTGRES_PASSWORD=ae -e POSTGRES_DB=warehouse -p 127.0.0.1:5441:5432 postgres:17-alpine
docker compose up -d --wait
Get-ChildItem migrations\*.sql | Sort-Object Name | ForEach-Object { Get-Content $_.FullName -Raw | docker compose exec -T db psql -q -U analytics -d analytics -v ON_ERROR_STOP=1 }
$hub = "postgresql://analytics:analytics@127.0.0.1:5433/analytics"
```

Company A, then its fingerprints (row count and an md5 over the rows, for the raw tables, for the marts and for the hub's stored snapshots), and a hash of the source files:

```powershell
.venv\Scripts\python.exe analytics-engineering/aquatics/onboard.py --config analytics-engineering/aquatics/companies/harbor.json --hub-dsn $hub
.venv\Scripts\python.exe analytics-engineering/aquatics/tenant_access.py --fingerprint harbor
.venv\Scripts\python.exe analytics-engineering/aquatics/tenant_access.py --fingerprint northshore
.venv\Scripts\python.exe analytics-engineering/aquatics/hub_onboard.py --fingerprint harbor-aquatics
.venv\Scripts\python.exe analytics-engineering/aquatics/hub_onboard.py --fingerprint northshore-guard
.venv\Scripts\python.exe analytics-engineering/aquatics/onboard.py --code-hash
```

```
company harbor: loaded 24278 raw rows
dbt build: pass 121, success 26
raw   rows 24278  checksum 1c2bc2375955df93a5ff4ef3229d0279
marts rows 9953  checksum 12e62d9488b23fe3b0fc2d3a60a942c5
hub: ... "rows_written": 1095, "status": "succeeded" ...      (9 seconds in all)

harbor raw   rows  24278  checksum 1c2bc2375955df93a5ff4ef3229d0279
harbor marts rows   9953  checksum 12e62d9488b23fe3b0fc2d3a60a942c5
northshore raw   rows      0  checksum 10be7f935b44693bf869508674d324f2     (md5 of no rows)
northshore marts rows      0  checksum 160b1cab658bb0214511f4ddb7656816
harbor-aquatics snapshots rows   1095  checksum 12cee7dfb5b4b1942208d4b5e83c1b2e
northshore-guard snapshots rows      0  checksum -
code hash: f37c0d9450faefc804e64aba004c0bd63bd0fb6bf64156be98e755f929853920
```

Company B, from its file, then the same measurements again:

```powershell
.venv\Scripts\python.exe analytics-engineering/aquatics/onboard.py --config analytics-engineering/aquatics/companies/northshore.json --hub-dsn $hub
# then the five fingerprint commands and --code-hash again
```

```
company northshore: loaded 4579 raw rows
dbt build: pass 121, success 26
tenant schemas: harbor, northshore
raw   rows 4579  checksum 2ec7a9c69865656502d78f2b80f59a30
marts rows 2647  checksum 2e66ea2f0fd95c2543b785977b19920b
hub: ... "rows_written": 1095, "status": "succeeded" ...      (9 seconds in all)

harbor raw   rows  24278  checksum 1c2bc2375955df93a5ff4ef3229d0279       same as before
harbor marts rows   9953  checksum 12e62d9488b23fe3b0fc2d3a60a942c5       same as before (dbt dropped and rebuilt every mart table in between)
northshore raw   rows   4579  checksum 2ec7a9c69865656502d78f2b80f59a30
northshore marts rows   2647  checksum 2e66ea2f0fd95c2543b785977b19920b
harbor-aquatics snapshots rows   1095  checksum 12cee7dfb5b4b1942208d4b5e83c1b2e   same as before
northshore-guard snapshots rows   1095  checksum b437ae711966d68f089bd88a05942bd1
code hash: f37c0d9450faefc804e64aba004c0bd63bd0fb6bf64156be98e755f929853920   same as before: no source file changed
```

The code hash depends on the exact files of a checkout, so it will differ on your machine; what matters is that it is equal before and after. The row counts and the checksums do not depend on the machine.`n`n| | Company A (harbor) before | after B | Company B (northshore) before | after |
|---|---|---|---|---|
| Raw rows | 24,278 | 24,278 | 0 | 4,579 |
| Mart rows | 9,953 | 9,953 | 0 | 2,647 |
| Hub snapshot rows | 1,095 | 1,095 | 0 | 1,095 |
| Checksums | equal | equal | | |

The hub snapshots are three metrics (invoices, invoiced amount, open balance) for each of 365 days. The two companies have different checksums there, as they should.

## Isolation, shown with a company's own reader role

```powershell
.venv\Scripts\python.exe analytics-engineering/aquatics/tenant_access.py --as-reader harbor --query "select count(*), count(distinct company_id), min(company_id) from aq_t_harbor.fct_revenue_monthly"
.venv\Scripts\python.exe analytics-engineering/aquatics/tenant_access.py --as-reader harbor --query "select count(*) from aq_t_northshore.fct_revenue_monthly"
```

```
(135, 1, 'harbor')                                    A's reader reads its own 135 rows, one company in them
permission denied for schema aq_t_northshore          A's reader asks for B's schema
permission denied for schema analytics_aqua           A's reader asks for the shared marts
permission denied for schema aq_raw                   A's reader asks for the raw rows
(0,)                                                  A's reader names B inside its own view: nothing
(36, 1, 'northshore')  /  permission denied for schema aq_t_harbor      the same from B's side
```

In the hub, the boundary is the one the rest of the repo uses: row level security on every tenant table, set from `app.tenant_id`. The request role, with tenant A set, sees A's snapshots and A's one connection and nothing of B's; with no tenant set it sees nothing. A's encrypted QuickBooks credentials open only with A's tenant and connection bound in, and fail with B's.

## The tests

```powershell
$env:AQ_REQUIRE_SERVICES = "1"
.venv\Scripts\python.exe -m pytest analytics-engineering/aquatics/test_second_company.py -q
```

`test_second_company.py` runs the scenario above (it resets the aquatics schemas of the warehouse and the `public` schema of the hub database first) and then checks:

- A's raw tables, marts and hub snapshots have the same row count and checksum after B is onboarded, table by table;
- B had no rows and no schema before and has its own after;
- the hash of the source files is the same before and after the second onboarding, and a third company, written to a temporary file, goes through the same code and leaves both others alone;
- onboarding A again changes nothing (rows, checksums, hub snapshots), and a bad company file is refused before any change;
- each company's reader sees only its own rows in every one of the 10 marts, is refused B's schema, the shared marts and the raw rows (both directions), and cannot write through a view or change the schema;
- in the hub, as the request role under row level security, A cannot read B's snapshots, connections or sync runs, and a credential decrypts only with its own tenant and connection;
- the invoices synced into the hub add up, month by month, to the revenue mart, for each company.

Counts and the guards broken on purpose are in the tests table of [analytics-engineering.md](analytics-engineering.md#tests-and-ci): `python analytics-engineering/aquatics/mutation_check.py --group db` breaks 13 guards of this scenario (a view that stops filtering by company, a reader granted the shared marts, a grant to everyone, a load that deletes every company's rows, a tenant id that no longer depends on the company, a credential bound to nothing, a sync window that skips months, void invoices served as live, and others), and each makes a test fail.

## Limits

- Both companies are generated. The "second company" is a second JSON file of the same shape, so what is shown is that nothing in the code is specific to the first one, not that every real company would fit the generator's tables.
- The QuickBooks side runs against a stand-in server written from the vendor's documentation, never a live company ([sources](AD_AND_BUSINESS_SOURCES.md)). The token it uses is a random value made for the run.
- The warehouse boundary is Postgres schema and role permissions over views, not row level security on the tables: a reader can use only the views of its own schema. A real deployment would also need login credentials per reader, which this scenario leaves out (the roles cannot log in; the tests switch to them).
- One machine, one Postgres per side, two companies and a third temporary one.

