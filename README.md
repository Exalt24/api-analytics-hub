# api-analytics-hub

[![CI](https://github.com/Exalt24/api-analytics-hub/actions/workflows/ci.yml/badge.svg)](https://github.com/Exalt24/api-analytics-hub/actions/workflows/ci.yml)

![The dashboard against a local stack: an API key unlocks it, 90 days of orders and sales read from stored Shopify data, an admin queues a sync, and a viewer key is shown its role and offered no sync](docs/demo.gif)

*Recorded against the local stack: docker Postgres, `seed_local.py` with real figures from a Shopify development store, the API and the built dashboard. [Full video](docs/demo.mp4).*

Multi-tenant analytics hub: external APIs are synced, normalised, stored in PostgreSQL, served by a backend and shown on a dashboard.

There are twenty-two connectors, each connected from the Access page and read every hour. **Shopify Admin GraphQL** is verified against a real development store. The other twenty-one (table in docs/connectors.md), the Shopee, Lazada and TikTok Shop marketplaces among them, ran against stand-in servers written from the vendors' documentation. The dashboard **never** calls a vendor API to render a page; it reads snapshots the sync wrote. A monthly PowerPoint report, built by an n8n workflow for each tenant, puts the sources side by side.

The table of what each connector was built and tested against, with the source documents, is in [docs/connectors.md](docs/connectors.md). The dashboard front end is on Vercel (https://analytics-hub-pi.vercel.app).

---

---

## Run it

Requirements: Docker (010 needs pgvector), Python 3.13, Node 20+, and `psql` (or the container's own, second form below). `nix develop` gives the same tools from a lock file ([docs/nix.md](docs/nix.md)).

```bash
# 1. Postgres
docker compose up -d --wait               # exposes 5433, deliberately not 5432; waits for the healthcheck

# 2. Backend
python -m venv .venv
. .venv/Scripts/activate                  # Windows, Git Bash. macOS or Linux: . .venv/bin/activate
pip install -r requirements.txt
export DATABASE_URL="postgresql://analytics:analytics@127.0.0.1:5433/analytics"
export CREDENTIAL_KEYS="1:$(python -c 'from app.crypto import generate_key; print(generate_key())')"
export DASHBOARD_ORIGIN="http://localhost:3100"

# migrations, in order, with the psql client
cat migrations/*.sql | psql "$DATABASE_URL" -v ON_ERROR_STOP=1
# or, without psql:
for f in migrations/*.sql; do docker compose exec -T db psql -q -U analytics -d analytics -v ON_ERROR_STOP=1 < "$f"; done

uvicorn app.api.main:app --port 8000

# 3. Dashboard
cd web && npm install && NEXT_PUBLIC_API_BASE=http://127.0.0.1:8000 npm run build
npm start -- -p 3100
```

`seed_local.py` needs the owner's Shopify development store (a two-line domain and token file); anyone else runs `python seed_demo.py` (sample figures, same keys). Both drop the `public` schema and print an admin and a viewer API key; `seed_local.py` applies 001 to 003, so run the rest after. Build and start the dashboard (not `npm run dev`, which did not hydrate) and open `http://localhost:3100`.

---

## Layout

`app/` holds the connectors, sync runner, API, change detection and monthly report; `migrations/` holds the SQL in order; `deploy/` holds a Caddyfile and six systemd units that are checked by `systemd-analyze verify` in a Debian container ([docs/deploy.md](docs/deploy.md)). `deploy/digitalocean/` is a Terraform setup for one DigitalOcean droplet with a firewall, a backup volume and monitor alerts; it was applied twice on a real DigitalOcean account and destroyed each time, and the run found and fixed two defects ([saved run](docs/test-runs/2026-11-06-digitalocean-apply.txt)). That run covered the droplet, firewall, backup volume and alerts, and the application units are exercised by the systemd container test above. Backups: [docs/backups.md](docs/backups.md); metrics: [docs/observability.md](docs/observability.md). File by file: [docs/layout.md](docs/layout.md).

---

## Architecture, briefly

Connectors translate and nothing else: each yields `CanonicalPoint` values, never a vendor's field names. Money is an integer in minor units with its currency beside it. History is accumulated in dated snapshots, not fetched. The tenant boundary is in the database: row level security is enabled and forced on every tenant table and the pool refuses to start as a role that can bypass it. Credentials are AES-256-GCM encrypted with the row bound in, and syncs are leased, not flagged. Each decision and why: [docs/architecture.md](docs/architecture.md).

---

## What else is in it

Each feature below has its own section in [docs/features.md](docs/features.md): what it does, what ran for real, what ran against a stand-in, the test and breakage counts, and the limits.

- **[Aquatics mart](docs/aquatics-mart.md).** Built and tested on generated sample data: a seeded generator for a swim school, a lifeguard staffing company and a pool service business that share one customer table and one location table, ten dbt marts that answer a director's questions (enrolment and retention by location and level, guard and instructor coverage gaps, certifications expiring in 30 days, revenue by line and month, visits per technician) and a Power BI project over them; 121 dbt tests each have a mutant that turns that test red (124 of 124 mutants caught).
- **[Second company onboarding](docs/second-company-onboarding.md).** Built and tested on generated sample data: a second company is onboarded from its JSON file alone with no source file changed, and the first company's row counts and checksums are identical before and after (24,278 raw rows, 9,953 mart rows and 1,095 hub snapshot rows), each company's reader is refused the other's schema, and 19 tests plus 13 guard mutants (13 of 13 caught) hold it.
- **[Ad platforms, business systems and the ad spend view](docs/features.md#ad-platforms-business-systems-and-the-ad-spend-view).** Google Ads, TikTok, Square, QuickBooks, Shopmonkey and Salesforce on stand-in servers, a Meta ad creatives export (389 tests, 74 breakages caught) and an ad spend view across three platforms.
- **[First party event tracking](docs/features.md#first-party-event-tracking).** A browser SDK of about 14 KB, a write-only collector role, and four reports (attribution, funnel, churn, revenue per person); 34 deliberate breakages caught.
- **[Grounded catalogue copy](docs/features.md#grounded-catalogue-copy).** An LLM copywriter that refuses a number it was not given; 30 tests and four mutation guards.
- **[Competitor price watch](docs/features.md#competitor-price-watch).** Competitor pages read in Chromium, matched to the catalogue, with person-approved prices synced to Shopify and Zoho Inventory.
- **[Job pipeline](docs/features.md#job-pipeline).** An hourly n8n workflow over ten job data vendors that scores a tailored resume and refuses any claim the applicant's facts do not hold.
- **[Prepaid wallet and billing ledger](docs/features.md#prepaid-wallet-and-billing-ledger).** A double-entry wallet under forced row level security, Stripe subscriptions, sales rep payouts through Stripe Connect, a signed webhook receiver and an ordering portal (368 tests, 182 breakages caught).
- **[Orchestration](docs/features.md#orchestration-asana-linear-azure-devops-approval-gates-and-a-spend-throttle).** One deduplicated ticket per pipeline failure, signed webhooks, an approval gate and a budget throttle; 1,715 tests and 165 breakages caught.
- **[Jira backlog cards](docs/orchestration.md#the-jira-integration).** A Jira Cloud REST API v3 client and webhook receiver: each pipeline failure becomes one Bug card, a repeat comments, a Done card is reopened through the project's workflow and a deleted one is filed again. Written from Atlassian's documentation and tested against a stand-in server; 56 tests, 22 of 22 breakages caught.
- **[Operations page](docs/features.md#operations-the-tools-that-act).** Shipments followed from Shopify's fulfillment webhook, receipts read and filed, a dispute desk, a Meta ad plan and a Page comment queue, each run from the app; anything that changes an account waits for a confirm. Built and tested against vendor stand-ins.
- **[Order shipped to tracking, customer event and task](docs/features.md#order-shipped-to-tracking-customer-event-and-task-klaviyo-clickup-17track-meta-shopify-dropbox-and-google-docs).** Seven more vendor clients and one order-shipped flow, with 636 new tests and 252 breakages caught.
- **[Attribute based access control (ABAC)](app/abac.py).** Each access key can carry its own limits on top of its role: a last day, no file downloads, and reports only from a chosen month. The decision is made from the attributes of the key, the record and the day, another account is refused first, and a deny beats any allow ([rules](app/access_rules.py), [tests](tests/test_access_limits_db.py)).
- **[Xero connector and bank reconciliation check](#xero-bank-reconciliation-check).** Sales invoices per day, and every unreconciled spend, receipt and invoice or bill payment per bank and credit card account; 76 tests, 27 of 27 breakages caught, tested against a stand-in server.
- **[Odoo and Amazon connectors](docs/COMMERCE_ERP_SOURCES.md).** An Odoo connector that has run against a stand-in server and against a real Odoo 19 Community server in Docker, and an Amazon Selling Partner API connector that has run only against its stand-in, both written from the vendors' saved documentation. `scripts/odoo_stock_check.py` also reads two warehouses and their stock from the same real server (14 checks).
- **Publishing to Pinterest and Bluesky (`app/social/`).** A Publish page connects an account, posts now or at a picked time and records what each network answered; the clients are written from the vendors' public documentation and tested against stand-ins, with passwords and tokens encrypted and no post sent twice.
- **Search queries.** The dashboard and each client's portal list the most clicked Search Console queries of the last 28 days and find the ones like a typed phrase, through pgvector inside row level security.
- **[Australia Post parcel price and tracking](docs/auspost.md).** A postage price and parcel tracking client written from Australia Post's public developer documentation and tested against a stand-in server, with JavaScript and Python call examples; a bad key, a rate limit and a malformed reply are each tested (51 tests, 18 of 18 breakages caught).
- **Support queue from Help Scout and Google reviews (`app/support/`).** A Help Scout Inbox API client (conversations, customers, tags) and a Google Business Profile reviews client (list and reply), written from the vendors' documentation and tested against stand-in servers. `scripts/support_queue.py` ranks open tickets by tag weights, waiting time and the customer's recent history, with unanswered 1 to 3 star reviews in the same queue, and prints why each item sits where it does; `python scripts/support_queue.py --demo` runs it on sample data (`tests/test_support_queue.py`, 73 tests with 40 of them seeded random worlds, 21 of 21 breakages caught).
- **[Jobber, ERPNext and NetSuite billing checks](docs/features.md#field-service-and-erp-billing-checks-jobber-erpnext-and-netsuite).** Clients for jobs, orders and invoices written from the vendors' documentation, and checks that find a completed job with no invoice and an invoice whose balance does not match the estimate, change orders and deposit; run only against stand-in servers.
- **[Field service clients and receipt reading](docs/features.md#field-service-clients-and-receipt-reading-servicem8-servicetitan-and-aws-textract).** ServiceM8, ServiceTitan and AWS Textract clients written from the vendors' documentation: token renewal, a SigV4 signer and a receipt check that flags a discount counted twice; 128 tests, 21 of 21 breakages caught, run only against stand-in servers.
- **[Monthly report](docs/features.md#monthly-report).** One month of stored snapshots as a PowerPoint deck, built per tenant by an n8n workflow.
- **[Report export from the dashboard](docs/features.md#report-export-from-the-dashboard).** CSV, Excel and PDF export from the Next.js Reports page, one row for each day with a chart and the change against the month before: 156 tests, 12 browser tests, 76 breakages caught.
- **[Cypress tests of the main dashboard](web/cypress/e2e).** 15 end-to-end tests of the built dashboard: sign in, the 90 day figures added up against what the API returned, an admin's sync and what a viewer is offered, and the loading, empty, error and permission states. CI runs them against the real FastAPI app and Postgres.
- **[Inventory planning](docs/features.md#inventory-planning).** Stockout-adjusted forecasts, reorder points, purchase order tracking and an Excel model with live formulas, run against a Shopify development store.
- **[Local SEO audit and competitor page teardown](docs/features.md#local-seo-audit-and-competitor-page-teardown).** Two standard library tools that audit a local business and tear down a landing page from files.
- **[Weekly product shortlist](docs/product-shortlist.md).** A sheet of candidate products in, a shortlist with margin per unit out: supplier price, shipping, GST and card fees taken off, the cheapest competitor compared, and every product left out says why (16 tests, 14 of 14 breakages caught, sample data). [One run on a real product](docs/product-research-heated-back-belt.md), a heated back belt for Australia: supplier prices read from AliExpress listings. Demand was checked in Google Trends.
- **[Power BI report](docs/features.md#power-bi-report).** A five table star schema, 27 DAX measures, a Power Query load from CSV files, two pages and 18 visuals; 56 figures match the CSV files, and a SQL Server 2022 version of the same figures. The `.pbip` project adds two tested row level security roles (17 of 17 checks), a drill through page, a phone layout and a paginated statement (7 page PDF, 34 of 34 figures matching).
- **[Subdomain client portals and e-signatures](docs/features.md#subdomain-client-portals-and-e-signatures).** Host-based portals where a client reads a month's figures, downloads the report and signs (16 tests, 14 live HTTP checks), an agency Signing page, and a hash chained e-signature audit log (228 tests, 66 guards caught).
- **[Change detection on a daily file](docs/features.md#change-detection-on-a-daily-file).** A 400,200 row day took 9.89 s and raised 2,371 events; the same file again, 0.
- **[Lakehouse](docs/features.md#lakehouse-pyspark-and-delta-lake).** A medallion pipeline on Spark and Delta Lake; 68 tests, 24 of 24 breakages caught.
- **[Analytics engineering](docs/features.md#analytics-engineering).** A dbt project (4 marts, 66 tests) on Postgres and BigQuery, Cube, reconciliation, OpenMetadata, Dagster, LookML and a logistics slice (3PL webhooks, Pub/Sub, partitioned BigQuery tables, bounded contexts, data product contracts, Kubernetes manifests, a Beam pipeline and an Airflow DAG).
- **[MSP automation](docs/features.md#msp-automation-a-powershell-module-and-an-entra-policy-baseline).** A PowerShell 7 module (1,058 Pester tests) with a ransomware triage, an inbox rule audit, Microsoft Purview and Veeam checks, a Windows Server lab (sfc repair, Remote Desktop session host), an Entra and Intune checker and a Kestra ConnectWise flow, run against stand-ins.
- **[HaloPSA, Hudu and Yeastar help desk clients](docs/features.md#msp-help-desk-clients-halopsa-hudu-and-yeastar-with-an-openclaw-turn).** Each client is written from the vendor's documentation and tested against a stand-in server; one [OpenClaw](openclaw/README.md) agent turn ran locally over them with a custom skill; 56 tests, 29 of 29 breakages caught.
- **[File server (NAS) lab](docs/features.md#file-server-nas-lab-shares-by-group-snapshots-and-a-proven-restore).** A Samba file server with snapshots, an off site copy and a restore check; 20 SMB tests, 21 breakages caught.
- **[Disaster recovery lab](docs/features.md#disaster-recovery-lab-protection-groups-in-bulk-and-an-iscsi-failover-drill).** A PowerShell script that builds, assesses and failover tests protection groups in bulk from a CSV through a replication manager REST API, then writes an as-built document with a runbook per group (a Zerto stand-in written from the public module's calls), and an Ansible set iSCSI target drill; 20 tests, 30 breakages caught, 6 more on the drill.
- **[SMS platform](docs/features.md#sms-platform-pieces-segments-smpp-a2p-10dlc-and-a-rate-limited-dispatcher).** A Texting page over a Postgres outbox and an SMPP 3.4 client: A2P 10DLC consent and quiet hours checked before a text is queued, delivery receipts, STOP obeyed and a prepaid wallet charged per segment, tested against a stand-in SMSC.

- **[KYC vendor connector](docs/features.md#kyc-vendor-connector-signed-requests-applicants-and-a-webhook-receiver-sumsub).** A Sumsub client and webhook receiver written from the vendor's saved documentation: signed requests, applicants by your own id, a digest checked over the raw bytes and each delivery applied once; 109 tests, 25 of 25 breakages caught, run only against a stand-in server.
- **[Office document samples](office/README.md).** Scripts that build a Word handbook (styles, contents page, tracked changes) and template, fillable, merged, split and signed PDFs, and a pricing workbook with XLOOKUP and a PivotTable. [One drafting example with Claude](office/drafting-example.md): the brief I gave and what I corrected.
- **[Gmail and session confirmation](docs/session-confirm.md).** A Gmail API client and a "Confirm your session" text and email flow with a Base44 JavaScript call example, written from the vendors' documentation and tested against stand-in servers, where a "yes" or "no" text marks the session and gets one automated reply.

---
- **[Timed store promotion](app/orchestration/promo_campaign.py).** A Klaviyo segment, automated flow and email campaign with email performance read back, Shopify blog publishing with basic SEO fields, and a Notion project management calendar for the campaign, written from the vendors' reference pages and tested against stand-in servers. The list, segment, welcome flow and campaign draft were also built on a free Klaviyo test account connected to a Shopify development store ([pictures and numbers](docs/klaviyo-test-account.md)). A two-step Zap that sends each new HubSpot contact to that account as a Klaviyo profile was built and run there ([one run, read back from Klaviyo](docs/zapier-hubspot-to-klaviyo.md)). `python scripts/promo_demo.py` runs it, and a `.replit` file sets the same run command.

## Xero bank reconciliation check

[`app/connectors/xero.py`](app/connectors/xero.py) reads the Xero Accounting API: invoices, bank transactions, payments and accounts. It is written from Xero's Accounting API documentation and tested against a stand-in Xero server on 127.0.0.1 ([`app/connectors/xero_fake.py`](app/connectors/xero_fake.py)); it has not called a Xero organisation.

`reconcile()` lists, for each bank, credit card and PayPal account, the money in the period that Xero does not mark as reconciled, with totals in and out, and flags each spend or receipt that has no document attached. It reads payments as well as bank transactions, because Xero's `BankTransactions` endpoint does not return payments applied to invoices and bills.

```python
connector = XeroConnector.from_env()   # XERO_TENANT_ID, with XERO_TOKEN_FILE (renews itself) or XERO_ACCESS_TOKEN (30 minutes)
for account in await connector.reconcile(window_start=date(2026, 11, 1), window_end=date(2026, 12, 1)):
    print(account.name, account.total_minor("in"), account.total_minor("out"), len(account.unreconciled))
```

The same connector writes invoices per day, the amount invoiced and the amount still due, for approved and paid sales invoices.

Limits: it reads Xero's reconciled flag, not the bank statement, so it cannot find a line the bank has and Xero does not, or compare closing balances. Transfers between accounts are not read. On the Access page the account is connected with your own Xero app (client id, secret and one approval), and the hub keeps the refresh token and renews the access token by itself.

```bash
python -m pytest tests/test_xero_connector.py -q   # 76 tests, 40 of them seeded random organisations
python tests/mutation_check_xero.py                # 27 hand-made faults; edits source, so use a copy
```

## AppFolio rent roll check

[`app/rentroll/reconcile.py`](app/rentroll/reconcile.py) compares an AppFolio Rent Roll export (CSV) with a master rent roll kept in Google Sheets (also downloaded as CSV) and writes one review list for a person to approve. It changes neither file.

```bash
python -m app.rentroll.reconcile --export examples/rentroll/appfolio_rent_roll_sample.csv \
    --master examples/rentroll/master_rent_roll_sample.csv --out review.csv
```

On the sample files it prints 2 new vacancies, 4 mismatches and 1 late balance:

```
kind,property,unit,field,master sheet,appfolio,approve
late balance,12 Sample Court - Sample Court,2,past due,,610.00,
mismatch,12 Sample Court - Sample Court,2,rent,1500,1525.00,
new vacancy,12 Sample Court - Sample Court,3,status,Occupied,vacant-unrented,
```

A new vacancy is a unit that is vacant or on notice with no new lease, which the sheet does not show yet. A mismatch is a different status, tenant, rent or lease end, or a unit found in only one file. A late balance is `Past Due` above `--min-past-due`. It stops and writes nothing on a missing column, a unit listed twice, an unknown status, an unreadable amount or date, or a unit count that disagrees with the export's footer.

Where the export layout comes from: AppFolio's report help needs an account, so the columns (`Unit`, `Tenant`, `Status`, `Rent`, `Lease To`, `Past Due`, the preamble, property banner rows and `N Units` footers) follow public descriptions of real exports, and columns are matched by name. It has been run on the sample files only, not on an export from a live AppFolio account, and it does not call AppFolio's Reports API (which needs a Plus or Max plan). An export with no footer cannot be checked for missing rows.

```bash
python -m pytest tests/test_rentroll.py -q    # 45 tests
python tests/mutation_check_rentroll.py       # 23 hand-made faults; edits source, so use a copy
```

## Affiliate commission check (GoAffPro)

`app/affiliate/reconcile.py` checks a GoAffPro sales export against the Shopify orders it pays commission on, and writes a review list with an empty approve column. It pays and changes nothing.

It holds a sale on a cancelled, unpaid, refunded or missing order, a commission that is not the rate times the subtotal after discounts, a discount code the order does not carry, a buyer who is the affiliate, and a duplicate row. It lists for a person to look at a sale credited by the coupon code alone, an order that used a creator's code with no sale in the export, and test orders.

```
python -m app.affiliate.reconcile check --sales examples/affiliate/goaffpro_sales_dev_store.csv --orders examples/affiliate/shopify_orders_dev_store.json --rate 15 --coupon CREATOR10=sample.creator@example.com --out review.csv
```

The example files come from the free GoAffPro app on a Shopify development store, with a test affiliate and two test orders.

## Norwegian business leads

[`norway_leads/`](norway_leads/README.md) builds two lead lists from Norway's public business register, with mobile numbers split from landlines for SMS. It drops closed businesses and duplicates, flags records that disagree, and updates from the register's change feed. One run on the full register read 1,181,248 entities.

## Business Profile posts and review replies

`app/gbp_content/` keeps a 30 day post calendar for several Google Business Profiles, publishes a post only after a named person approves it, once, on its date, and sorts reviews into reply, queue or escalate. A fall in the average rating raises a notification, `health.py` lists what a listing is missing, and `citations.py` finds directory entries whose name, address or phone disagree. It is built and tested against a stand-in server written from Google's documentation; the limits, the policy rules and their sources are in [docs/GBP_CONTENT_SOURCES.md](docs/GBP_CONTENT_SOURCES.md).

```bash
python scripts/gbp_content.py demo --out out/            # sample businesses and reviews; writes out/calendar.html
```

## Order quantity limit (Shopify Function)

`extensions/order-quantity-limit/` is a cart and checkout validation Function. A product carries its limit in the metafield `custom.max_per_order`; the Function adds up that product's quantity across every cart line and refuses the cart with "You can order at most N of <product>." when it is over. Shopify runs it, so the theme cart and the Storefront API are held to the same limit.

`npm test` inside the folder runs the unit tests. `live_check.mjs` reads the behaviour back from the development store: three units accepted and four refused through the Storefront API, and the fourth unit refused by the theme's `/cart/add.js` with status 422. Released as app version `order-quantity-limit-1` and switched on as a validation in the development store (December 2026).

## Testing
```bash
python -m pytest tests/ -q
python tests/mutation_check.py            # all 300 hand matched guards; edits source, so use a copy
cd web && npm test                        # 706 tests, 11 need the S3 stand-in
cd web/cypress && npm ci && npx cypress run   # 15 tests; needs the API and the built dashboard running (docs/TESTING.md)
```

Every other command (the mutation harnesses for each part, the Pester suite, the Windows lab, the browser tests and the live store check), run dates, outputs, skips and the 2,779 syntax tree mutants: [docs/TESTING.md](docs/TESTING.md).

**Load test.** A k6 run of the dashboard's read paths against the real API and Postgres found that `select max(synced_at)` on every `/api/kpis` call, and the `/api/runs` sync log, each read a tenant's whole history; two indexes ([030](migrations/030_read_path_indexes.sql)) cut the database's execution time of the same load by about three quarters and raised requests per second by 13 to 37 percent, on one machine with generated data. Method, numbers and limits: [docs/load-testing.md](docs/load-testing.md), [runs](docs/test-runs/2026-12-09-load-test-before-after-summary.txt).

**Delivery numbers.** [`app/orchestration/dora.py`](app/orchestration/dora.py) computes the four DORA numbers (deployment frequency, lead time for changes, change failure rate and time to restore) from a workflow's run history and the commit times. Run on this repository's own `ci.yml` history for 30 days it printed about 4 green runs a day, a median of about 17 minutes from commit to a green run, about one run in five failing, and a median of about 30 minutes to the next green run ([record](docs/test-runs/2026-12-17-dora-on-own-ci-history.json)). Those numbers describe this repository's own CI build and test workflow. Tests: [tests/test_orch_dora.py](tests/test_orch_dora.py), nine cases including 60 seeded random histories.

**Azure Monitor as code.** [`devops/azure-monitor/monitoring.bicep`](devops/azure-monitor/monitoring.bicep) describes an Application Insights resource on a Log Analytics workspace, an availability test of the health endpoint, an alert when availability drops under 90 percent, an email action group and a Cost Management budget. It compiles with the Bicep compiler with no warning, and a planted type error is reported as one; the compiler did not check an invalid alert operator, and nothing was deployed because creating an Azure subscription asks for a card ([record](docs/test-runs/2026-12-17-azure-monitor-bicep-compile.txt), [tests](tests/test_azure_monitor_bicep.py)).

---

Open items, in the order I would do them: [docs/roadmap.md](docs/roadmap.md).

