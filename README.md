# api-analytics-hub

[![CI](https://github.com/Exalt24/api-analytics-hub/actions/workflows/ci.yml/badge.svg)](https://github.com/Exalt24/api-analytics-hub/actions/workflows/ci.yml)

![The dashboard against a local stack: an API key unlocks it, 90 days of orders and sales read from stored Shopify data, an admin queues a sync, and a viewer key is refused with its reason](docs/demo.gif)

*Recorded against the local stack: docker Postgres, `seed_local.py` with real figures from a Shopify development store, the API and the built dashboard. [Full video](docs/demo.mp4).*

Multi-tenant analytics hub: external APIs are synced, normalised, stored in PostgreSQL, served by a backend and shown on a dashboard.

There are nineteen connectors. **Shopify Admin GraphQL** is verified against a real development store. Eighteen more (table below) ran against stand-in servers written from the vendors' documentation. The dashboard **never** calls a vendor API to render a page; it reads snapshots the sync wrote. A monthly PowerPoint report, built by an n8n workflow for each tenant, puts the sources side by side.

| Source | Built and tested against |
|---|---|
| Shopify | a real development store |
| Google Analytics 4 | a stand-in server ([sources](docs/GA4_SOURCES.md)) |
| Meta Ads | a stand-in server ([sources](docs/META_SOURCES.md)) |
| Meta ad creatives | a stand-in server ([sources](docs/META_SOURCES.md#ad-creatives)) |
| Search Console | a stand-in server ([sources](docs/GSC_SOURCES.md)) |
| Google Ads, TikTok Ads, Google Business Profile, Square, QuickBooks Online, Shopmonkey, Salesforce | a stand-in server each ([sources](docs/AD_AND_BUSINESS_SOURCES.md)) |
| Harvest (time, budgets), Microsoft Graph (SharePoint, Teams, Excel) | a stand-in server each ([how](docs/harvest-graph.md)) |
| Shopee Open Platform, Lazada Open Platform, TikTok Shop Partner API (orders per day: orders, cancellations, units, gross sales, refunds) | a stand-in server each, written from the vendors' saved documentation: no partner app or seller account is held and none was used ([sources](docs/MARKETPLACE_SOURCES.md), [field mapping](docs/MARKETPLACE_FIELD_MAPPING.md), [run records](docs/test-runs/)) |
| Amazon Selling Partner API (orders), Odoo 19 (confirmed sales orders) | Amazon: a stand-in server only, no seller account is held. Odoo: a stand-in and a real Odoo 19 server in Docker ([sources](docs/COMMERCE_ERP_SOURCES.md), [Odoo run](docs/test-runs/2026-12-05-odoo-live.txt)) |
| Autotask PSA (tickets, technician time) | a stand-in server only: written from the vendor's public documentation and tested against a stand-in server, never a live database ([sources](docs/MSP_SOURCES.md#autotask-psa)) |
| NinjaOne (RMM: devices, active alerts) | a stand-in server only: written from the vendor's public documentation and tested against a stand-in server, never a live tenant ([sources](docs/MSP_SOURCES.md#ninjaone-rmm)) |
| ConnectWise Manage (PSA: tickets, technician time) | a stand-in server only: written from third party descriptions of the API (not ConnectWise's own pages: its documentation needs a login that refuses a free email address) and tested against a stand-in server, never a live tenant ([sources](docs/MSP_SOURCES.md#connectwise-manage-psa)) |
| A fulfilment partner's order API (outbound) | a stand-in server ([contract](docs/fulfillment.md)) |
| n8n | a real n8n 2.44.6 container, seven runs read node by node |
| Asana (tasks, comments, webhooks) | a real free Asana account for the client, the webhook handshake and the failure to ticket flow ([orchestration](docs/orchestration.md)) |
| Linear (issues, comments, labels, webhooks) | a real free Linear workspace for the client, the failure to ticket flow and signed webhook deliveries ([orchestration](docs/orchestration.md#the-linear-integration)) |
| Azure DevOps (Boards work items, approvals, build timeline) | a stand-in server only: written from Microsoft's saved pages, no organization was made ([orchestration](docs/orchestration.md#what-ran-for-real-and-what-did-not)) |
| Klaviyo (events, profiles, list adds), ClickUp (tasks, comments, signed webhooks), 17TRACK (register, status webhook) and Meta Marketing API campaign writes | stand-in servers only, written from the vendors' saved pages ([sources](docs/COMMERCE_TOOLS_SOURCES.md)); one read-only call to a ClickUp lab workspace confirmed the auth header |
| Meta Page comment automation and ad ranking, Shopify customer profiles with disputes and a dispute desk, Dropbox uploads and shared links, Google Docs writes | stand-in servers written from the vendors' saved pages; customers, orders and profiles read from a real Shopify development store (its disputes list came back empty, so a dispute that exists ran on the stand-in only); a real Google Docs and Drive run on a scratch document of mine ([run](docs/test-runs/2026-12-10-google-docs-live.txt)); no Meta or Dropbox account was used ([sources](docs/COMMERCE_TOOLS_SOURCES.md)) |

The dashboard front end is on Vercel (https://analytics-hub-pi.vercel.app).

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

`app/` holds the connectors, sync runner, API, change detection, monthly report and `sms.py` and `messaging_inbound.py`, the signed Twilio STOP and Resend bounce receiver ([docs/sms.md](docs/sms.md)). `migrations/` holds the SQL in order. Backups: [docs/backups.md](docs/backups.md); metrics: [docs/observability.md](docs/observability.md). `deploy/` holds a Caddyfile and four systemd units; `deploy/run_units_on_systemd.sh` boots a real systemd as PID 1 in a Debian container, installs the units with stand-in executables and checks that the timer fires the service on its own schedule, that it runs as its own user and that a failed backup starts the alert check ([docs/deploy.md](docs/deploy.md); the DigitalOcean droplet setup in [docs/digitalocean.md](docs/digitalocean.md) was applied and destroyed on a real account on 2026-11-06, and the application's own checks run in containers on one machine). File by file: [docs/layout.md](docs/layout.md).

---

## Architecture, briefly

Connectors translate and nothing else: each yields `CanonicalPoint` values, never a vendor's field names. Money is an integer in minor units with its currency beside it. History is accumulated in dated snapshots, not fetched. The tenant boundary is in the database: row level security is enabled and forced on every tenant table and the pool refuses to start as a role that can bypass it. Credentials are AES-256-GCM encrypted with the row bound in, and syncs are leased, not flagged. Each decision and why: [docs/architecture.md](docs/architecture.md).

---

## Ad platforms, business systems and the ad spend view

Google Ads, TikTok, Square, QuickBooks, Shopmonkey and Salesforce are written from the vendors' public documentation and ran against stand-in servers. Salesforce adds a lead matcher ([docs/salesforce.md](docs/salesforce.md)). `app/report/adspend.py` puts Google Ads, Meta and TikTok side by side. Limits: [docs/ad-spend.md](docs/ad-spend.md).

- **Meta ad creatives.** `scripts/meta_creatives.py` writes a CSV and a JSON file with every ad's copy, destination links, video source and permalink, shareable preview link and post link across campaigns. Built from Meta's pages and run only against a stand-in server. 389 tests, 74 breakages each caught: [docs/meta-creatives.md](docs/meta-creatives.md).

---

## First party event tracking

Besides reading vendors, the hub collects its own events. `sdk/` is a small browser SDK (TypeScript, no dependencies, about 14 KB unminified): nothing is stored or sent before consent, the page path goes without its query string, utm values and ad click ids are read from the landing URL, and events are queued, batched and retried with backoff. `POST /api/events` takes a batch with a write only key (the new `collector` role, which can add events to its own tenant and read nothing), checks each event on its own, stores each event id once, and works out the channel at ingest. Four reports read what was stored: attribution (first touch, last touch and linear over a 30 day window, the credit always adding up to the purchase), a funnel, churn by first channel and revenue per person. Tenant isolation is the same row level security as every other table. Run against Postgres as the request role, and the SDK was driven under Node with the real `fetch`; no browser page has loaded it. Attribution here is rule based, not causal. The rules, the limits and the run are in [docs/events.md](docs/events.md); the 34 deliberate breakages are in [docs/test-runs/2026-12-12-events-tests.txt](docs/test-runs/2026-12-12-events-tests.txt).

---

## Grounded catalogue copy

`app/ai/catalog_copy.py` is an LLM copywriter for product meta descriptions that refuses to publish a number it was not given: `verify_grounded` rejects any row whose figures are not in the product facts. Against a live model it invented nothing with the rule. 30 tests and four mutation guards: [docs/catalogue-copy.md](docs/catalogue-copy.md).

---

## Competitor price watch

`app/price_watch/` reads competitor pages in Chromium (Playwright). It matches them to the catalogue (an uncertain match waits for a person), reports where a competitor's landed price beats ours without breaking a floor, and syncs person-approved prices to Shopify and Zoho Inventory. Tested against stand-in pages and vendor servers written from the vendors' [documentation](docs/vendor-contract/README.md). Details: [docs/price-watch.md](docs/price-watch.md).

---

## Job pipeline

An hourly n8n workflow pulls ten job data vendors, normalises and dedupes them, archives the raw JSON, embeds each new job into Qdrant and scores a tailored resume and cover letter that refuses any claim the applicant's facts do not hold. A form filler types a field only at 0.95 confidence; the rest go to a review queue, and the answer resumes the run.

Run against stand-ins, real Redis, Qdrant, RabbitMQ, Postgres and n8n ([output](docs/test-runs/2026-11-17-job-pipeline-n8n.txt)), with the embeddings and a chat model live ([output](docs/test-runs/2026-11-17-job-pipeline-live.txt)). Not pointed at a vendor account or an employer's application form. [Details](docs/job-pipeline.md), [vendors](docs/job-vendors.md).

---

## Prepaid wallet and billing ledger

`app/billing/` is a prepaid wallet with a double-entry ledger in integer minor units under forced row level security: an unbalanced transaction cannot commit and a wallet cannot go below zero. Top-ups (card, or a hosted Stripe Checkout session), refunds, subscriptions and a signed webhook receiver run through a Stripe provider interface (the official SDK against stripe-mock), with an idempotency key on every money command: [docs/billing.md](docs/billing.md). A marketplace layer, Stripe Connect, adds Express accounts, destination charges with a platform fee, transfers and reversals to providers, and payouts as the connected account, run against stripe-mock: [Stripe Connect for a marketplace](docs/billing.md#stripe-connect-for-a-marketplace).

- **Ordering portal.** Python, FastAPI, asyncpg and Postgres row level security: Stripe bank debit (ACH) and invoices run against stripe-mock, a partner fulfilment connector with signed status events and a hash chained audit log run against a stand-in partner, and a four role access matrix enforced in the API and in the database. 368 tests, 182 breakages each caught: [bank debit and invoices](docs/billing.md#bank-debit-ach-invoices-and-commissions), [fulfilment](docs/fulfillment.md), [roles](docs/access-matrix.md).

- **Stripe webhooks: refunds, disputes and cancellations.** `POST /api/billing/webhooks/stripe` checks the `Stripe-Signature` header (the timestamp window and the v1 HMAC over the raw body) before it reads anything, claims each event id once in the same Postgres transaction that applies it, and handles `charge.refunded`, `charge.dispute.created`, `charge.dispute.closed` and `customer.subscription.deleted`: a refund reverses only the newly refunded part, a dispute holds the disputed credit out of the wallet and a win returns it or a loss writes it off, and a cancellation ends the subscription for good. An event that arrives before the payment it depends on is held and applied when the payment is, one that can never apply is dead-lettered with a notice, and every attempt leaves an append-only audit row. Run against stripe-mock and against events built from Stripe's documented shapes and signed with its scheme, never against a Stripe account. 42 new tests (25 of them seeded worlds of late, repeated and reordered events) and 21 deliberate breakages each caught: [receiver](docs/billing.md#the-webhook-receiver), [guards](docs/test-runs/2026-12-01-stripe-webhook-mutation.txt).

---

## Orchestration: Asana, Linear, Azure DevOps, approval gates and a spend throttle

`app/orchestration/` turns a pipeline failure log into one deduplicated Asana task, Linear issue or Azure DevOps Boards work item (a repeat comments, a closed ticket is reopened, a lost answer never becomes a second ticket), receives Asana webhooks (the `X-Hook-Secret` handshake, `X-Hook-Signature` checked over the raw body, one claim per event, a dead letter and a hash chained audit trail) and Linear webhooks (`Linear-Signature` over the raw body and a one minute timestamp window), holds a release behind an Azure DevOps Environment approval and audits that the requester cannot approve their own run, blocks a run whose measured numbers drifted, and decides allow, cap or pause for an agent budget from an Azure Cost Management style export.

**What was real:** the Asana client, a real webhook handshake and signed event, and the whole failure to ticket flow ran against a free Asana account ([run](docs/test-runs/2026-12-01-asana-live.txt)), an Asana Rule fired on a ticket the flow added ([run](docs/test-runs/2026-12-01-asana-rule.txt)), and the Linear client, three signed webhook deliveries and the same flow ran against a free Linear workspace ([run](docs/test-runs/2026-12-01-linear-live.txt)). **What was not:** a free Azure DevOps organization could not be made because the sign up asks for an Azure subscription, so the Azure DevOps client and `devops/azure-pipelines.yml` ran only against a stand-in server and a schema check; the spend throttle read a generated export, and no Azure subscription is held. 1,650 tests and 143 deliberate breakages, each caught: [docs/orchestration.md](docs/orchestration.md), [sources](docs/ORCHESTRATION_SOURCES.md), [Not tested](docs/orchestration.md#not-tested).

---

## Order shipped to tracking, customer event and task: Klaviyo, ClickUp, 17TRACK, Meta, Shopify, Dropbox and Google Docs

`app/orchestration/` also holds four more vendor clients and one flow that ties three of them. `klaviyo.py` records events (retried after a lost answer only when the event carries a `unique_id`, which the vendor uses to drop a repeat), upserts profiles and adds them to lists in chunks of 1000, with the `revision` header on every call. `clickup.py` creates, updates and comments on tasks, finds a task by its tag before it creates one (the create call has no idempotency key), waits for the `X-RateLimit-Reset` time on a 429, and checks `X-Signature` over the raw bytes of a webhook delivery with one handling per `{webhook_id}:{history_item_id}`. `track17.py` registers tracking numbers 40 at a time, counts "already registered" as success, sorts every rejection into a class (bad format, carrier not detected, quota, key) and receives the `TRACKING_UPDATED` push after checking its `sign` header. `meta_ads_write.py` creates a campaign paused and capped, pauses it, sets or lifts a spend cap, and moves an ad set's daily budget by at most a set step and never past a ceiling. `ship_flow.py` runs order shipped, 17TRACK register, Klaviyo `Order Shipped` event and ClickUp task as three steps that each guard against a repeat, so a run that stopped half way is just run again, and turns a Delivered or Exception push into a customer event, a completed task or a raised priority.

**What was real:** one read-only call to a ClickUp workspace I own, which confirmed the auth header ([run](docs/test-runs/2026-12-10-clickup-live-read.txt)). **What was not:** no Klaviyo, 17TRACK or Meta account was used, so those three clients ran only against stand-in servers written from each vendor's saved pages ([sources](docs/COMMERCE_TOOLS_SOURCES.md)). 94 tests, with seeded random worlds that inject faults on all three servers and then count what each service ended up holding ([run](docs/test-runs/2026-12-10-commerce-tools-pytest.txt)), and 88 deliberate breakages, each caught ([run](docs/test-runs/2026-12-10-commerce-tools-mutation.txt)).

`meta_page_comments.py` reads a Page's posts and comments, and replies, hides or deletes by keyword and intent rules, with a review queue for what a person must read, a ledger that stops a repeat reply (a reply whose answer was lost is looked for before anything is resent) and a `feed` webhook receiver that checks `X-Hub-Signature-256` over the raw bytes and takes each comment once. `meta_ad_rank.py` ranks ads by return on ad spend in integers, labels each winner, learning, hold or dead, and writes a dry run plan (pause a dead ad, raise a winner's ad set budget one bounded step) that `apply_plan` carries out once, with an audit row each; building it found that the first run's budget step computed 15 percent of 100 as 114 in floats, now exact. `shopify_risk.py` builds a customer profile (orders, refunds, disputes, chargebacks, Shopify's own order risk) from the Admin GraphQL API with no personal fields. `dispute_desk.py` sits on its disputes read: a queue of the disputes that need a response ranked by evidence deadline, a checklist of evidence per dispute reason set against what the order holds, and counts by status and reason with the win rate and the money at stake per currency (the status, type and reason values come from the enum pages saved beside the object pages). `dropbox.py` uploads in one request or an upload session and checks the content hash after, reuses an existing shared link, follows a folder by cursor and receives the change webhook. `google_docs.py` appends headings and text with UTF-16 index arithmetic and a revision guard, reads the document back and exports it to PDF. **What was real:** customers and orders from a real Shopify development store ([run](docs/test-runs/2026-12-10-shopify-risk-live-read.txt)), and a scratch Google document created, appended to, read back, exported and moved to the trash ([run](docs/test-runs/2026-12-10-google-docs-live.txt)). **What was not:** no Meta or Dropbox account was used, and the Shopify Payments disputes, the desk included, ran on a stand-in because the store holds none. 636 new tests, and the harness now holds 252 deliberate breakages, each caught ([sources](docs/COMMERCE_TOOLS_SOURCES.md)).

---

## Monthly report

`scripts/monthly_report.py --month 2026-10 --tenant <uuid>` turns one month of stored snapshots into a PowerPoint deck: seven slides for a store, up to ten with a website, ads and search. The narrative is a fixed template; a model's text is used only if every figure in it is computed.
**The monthly run.** `POST /api/reports/monthly` builds the same deck byte for byte and says whether it was delivered, so a rerun sends nothing. [The n8n workflow](n8n/monthly_report.workflow.json) calls it for each tenant at 13:00 UTC on the first of the month; ([output](docs/test-runs/2026-10-26-n8n.txt)). `--drive-folder <id>` uploads the deck to Google Drive ([detail](docs/drive-delivery.md)). [Method and limits](docs/MONTHLY_REPORT.md).


---

## Report export from the dashboard

The Reports page in `web/` (Next.js App Router, strict TypeScript, Tailwind CSS 4, shadcn/ui) exports a tenant's month as CSV, Excel or PDF through Server Actions with Zod checks. An optional AI summary passes a code guard that refuses any figure not in the data. Tested on real Postgres and a free Neon project ([detail](docs/web-reports.md#the-neon-run)): 156 tests, 12 browser tests, 76 deliberate breakages each caught.

---

## Inventory planning

![The Inventory page on the plan stored from the development store: two shortages, a purchase order draft for a supplier and the start of the planning table](docs/inventory.png)

`app/inventory/` reads **Shopify inventory levels per product variant** and keeps them as dated snapshots in Postgres for each tenant under forced row level security, beside the order lines sold. It works out a **stockout-adjusted forecast**: the daily sales velocity of each SKU and variant is the units sold over the days it was on sale, so ten days with an empty shelf do not read as demand falling. From the supplier's lead time and the variation in demand it gives **days of cover, a reorder point and safety stock**, and a suggested order in whole packs. A dated promotion factor a person enters lifts the forecast. Variants are ranked into ABC classes by sales contribution and labelled an **all-time best seller, a rising best seller or a slow mover**. Each shortage raises one alert, once. The `/inventory` page is the **inventory dashboard with exception alerts** and writes a **supplier purchase order draft** for each supplier as CSV, Excel or a Google Sheets paste.

Run against the owner's Shopify development store, read only: 38 variants and 28 order lines, with five variants and 25 test orders made for the run and removed after it. Lead times and promotions are supplied as inputs, and the stockout adjustment is shown on a constructed history ([the run](docs/test-runs/2026-11-24-inventory-planning-dev-store.txt)).

**Purchase order tracking.** An order is made from the plan's draft and moves through draft, ordered, confirmed, shipped, partly received, received or cancelled by a transition table the database enforces. What is still on order counts as inbound stock, so an order that lands in time raises no shortage and no second order ([rules and limits](docs/inventory-planning.md#purchase-order-tracking)).

**Shipment report.** `scripts/shipment_report.py` reads a shipments CSV (tracking numbers with 17TRACK's status words) and lists what to chase, each parcel with the carrier's problem, never scanned, stuck with no event for days, or late against its promise, then each carrier's median and 90th percentile transit days from delivered parcels with the open ones past their promise printed beside them, and what each carrier cost in shipping (total and average per parcel, in whole minor units, one currency per file). Run on twelve invented shipments; the file is the input, so nothing reads a carrier live ([rules and limits](docs/inventory-planning.md#shipment-report-what-to-chase-and-how-each-carrier-performs)).

**Excel model with live formulas.** `inventory_plan.py workbook`, or the page's download, writes Inputs, Plan (supplier lookup, cover, safety stock, reorder point, order and shortage flag as formulas), Classes (`COUNTIFS`, `SUMIFS`), Scenario (before and after the promotion factor), **Pivot** (a pivot style summary by supplier and class, built from `SUMIFS` and `COUNTIFS` because openpyxl cannot write a native pivot table) and **Lookup** (a SKU search box and a table of every variant, each figure a `VLOOKUP` into Plan, with the supplier's lead time and minimum order `VLOOKUP`ed from Inputs). Each computed cell, the Pivot cells and every `VLOOKUP` result is recalculated in LibreOffice and compared with the Python plan, and a one unit change in an input fails the check ([run](docs/test-runs/2026-11-24-inventory-orders-and-workbook.txt), [how](docs/inventory-planning.md#the-plan-workbook)).

A worked example, the formulas, the rule for a day with no snapshot and the limits (seasonality is out of scope): [docs/inventory-planning.md](docs/inventory-planning.md#a-worked-example).

---

## Local SEO audit and competitor page teardown

Two standard library tools in `app/seo/`, run from `scripts/` and tested on fixture files with no network ([detail](docs/local-seo-and-page-teardown.md)).

**`scripts/local_seo_audit.py`** audits a local business from files: **Google Business Profile completeness** (a weighted checklist and what is missing or thin), **NAP consistency** of the name, address and phone across the profile, the site and a citations list (formatting differences kept apart from real mismatches), and **review velocity** over 30, 90 and 365 days from a review dates CSV, with a fix first list. **`scripts/page_teardown.py`** tears down one public landing page: headline and ad copy style, calls to act, forms and fields, hidden attribution fields, lead capture steps and tracking pixels, loaded politely (robots.txt first, one page, no JavaScript) or read from a saved file.
---

## Power BI report

![Power BI Desktop, Sales and ads page: cards, daily net sales with a seven day average, ad spend by month, a month table](docs/powerbi/sales-and-ads.png)

`powerbi/` holds a Power BI report over the same snapshot tables: a five table star schema, 27 DAX measures, two pages and 18 visuals, on sample figures. `powerbi/check_model.py` runs the measures against 56 figures worked out from the CSV files: all match, and one dollar changed in the data fails six. [Details](docs/powerbi.md).

`sqlserver/` holds the same figures as T-SQL on SQL Server 2022 in Docker: typed tables with keys and checks, a load procedure that holds bad rows back in a quarantine table with the reason, a daily table the report views read, window-function views and a data checks list. `sqlserver/check_sqlserver.py` compares the views with the same 56 figures: all match, one dollar changed in a day fails six, and seven bad rows are all held back. [Details](docs/sqlserver.md).

---

## Subdomain client portals and e-signatures

A Next.js proxy reads the Host header and rewrites a one label subdomain to an internal route; a key opens a portal only when its tenant's row carries that host's slug. 16 tests, 14 live HTTP checks, 8 breakages caught: [docs/portals.md](docs/portals.md).

**E-signatures.** A client reads a document's SHA-256 and a versioned consent text, types their full name and signs once; the record links into a hash chained, append only audit log, and `verify` names the row or byte that changed. 212 tests over 50 seeded worlds and 63 guards, each caught. A tamper-evident record, not a certified e-signature service, not legal advice: [docs/esign.md](docs/esign.md).

---

## Change detection on a daily file

`app/changes.py` loads one day of about 400,000 carriers, finds the few that changed with one hash compare, keeps every change in history and raises each alert once behind a UNIQUE key. Measured on 2026-10-24 (sample data): a 400,200 row day took 9.89 s and raised 2,371 events; the same file again raised 0. Method and limits: [docs/change-detection.md](docs/change-detection.md).

---

## Lakehouse: PySpark and Delta Lake

`lakehouse/` is a medallion pipeline over the hub's own daily figures, on open source Spark 4.1 and Delta Lake 4.3 on one machine. The Spark code never ran on Databricks; the same layers written as SQL did, on a Free Edition workspace ([run](docs/databricks)). 68 tests; 24 of 24 breakages caught. [Details and limits](docs/lakehouse.md), [runbook](lakehouse/RUNBOOK.md).

---

## Analytics engineering

`analytics-engineering/`: a dbt Core project (4 marts, 66 tests) run on Postgres and on a free BigQuery project, a Cube semantic layer, a local model answering 32 questions with Cube queries (85 of 96 trials right), a reconciliation that catches a planted variance, an OpenMetadata glossary, a Looker Studio report and Slack alerts, and a separate incremental dbt model with a test against a full refresh, on sample data written for the project. [Results and limits](docs/analytics-engineering.md).

---

## MSP automation: a PowerShell module and an Entra policy baseline

`msp-powershell/MspAutomation` is a PowerShell 7 module: NinjaOne, ConnectWise and Microsoft Graph REST helpers, an alert remediation runbook that opens a ticket only when the alert did not clear, ticket auto-triage, patch orchestration (an approval policy, maintenance windows per client tier, success proved from the pending list and the history, a ticket only on failure), user onboarding and offboarding through Graph with a completion report that counts only what it read back, rollback for each, inventory drift between NinjaOne and ConnectWise with an optional fix, and a run log with an automation report (success rate, ticket reduction, an estimate of minutes saved that is labelled an assumption, service levels, Prometheus text). 922 Pester tests (seeded random worlds checked against Python oracles that read the same rules files), PSScriptAnalyzer clean, 446 guards broken on purpose. Written from the vendors' public documentation, each page saved with a note of what it leaves unstated, and tested against stand-in servers written from the same pages, never a live tenant. The Windows executor ran for real on a Windows Server 2022 Evaluation machine built further down (not under a NinjaOne agent), and that first run found and fixed two defects ([docs/msp.md](docs/msp.md#the-powershell-module), [runbooks](docs/msp-runbooks.md)).

`msp-powershell/lab/` builds a Windows Server 2022 Evaluation machine from one script, on a Windows 11 PC with no administrator rights (QEMU with the Windows Hypervisor Platform, an unattended install from a generated answer file, PowerShell remoting over HTTPS), and promotes it to the domain controller of a new forest. It then builds and reads back Active Directory DNS records and a reverse zone, a DHCP scope authorized in Active Directory with options, an exclusion and a reservation, an OU tree with four GPOs and the domain password and lockout policy (checked on the domain controller after `gpupdate /force`),
and ten users and four groups from a CSV with a drift check and an undo; then it runs the module's Windows executor and the alert remediation runbook inside it, with a reading of the machine before and after each action. 119 tests read the state back from the machine; the parts that need no Windows run in the Linux CI job. One domain controller and no second machine: no domain member, no replication partner, no DHCP lease, no time source for `resync-time`, an evaluation licence ([docs/windows-lab.md](docs/windows-lab.md)).

**Active Directory migration** (`msp-powershell/lab/guest/AdMigration.Lib.ps1`, run on that machine by `Invoke-WindowsLab.ps1 -Phase Migration`): users and their security group memberships move from a legacy OU into a target OU of the same domain from a YAML or CSV mapping, with the account name and user principal name renamed. A dry run lists every planned move and every conflict (a name or principal name that is taken, a missing target OU or group) and changes nothing; the apply journals each step, and its report counts an account only after reading it back from Active Directory; the undo returns only what the journal names. On that machine, 7 of 10 accounts moved and read back Verified while 3 conflicts were listed and left alone, then 10 of 10 after the conflicts were cleared, and the undo restored 9 and skipped 1 that somebody else had moved. 92 Linux tests against an in-memory directory (40 seeded worlds in which migrating and undoing must leave the directory as it started), 84 deliberate breakages each turn a test red, and 13 more tests read the guest.
Not tested on: a migration between two domains or forests (the forest built here has one domain), SID history, password migration, replication or Entra ID sync ([docs/windows-lab.md](docs/windows-lab.md#active-directory-migration)).

`app/policy_baseline/` reads Conditional Access, Intune compliance and Microsoft Defender for Endpoint policies from Microsoft Graph and reports drift from a baseline file per tenant: MFA for admins, legacy authentication blocked, a compliant device required, a break glass exclusion on every enabled policy that could lock the accounts out, report-only versus enabled, an assigned EDR policy, antivirus settings by definition id. Written from 26 saved Microsoft pages and tested against a stand-in Graph server, never a live tenant: 150 tests, 700 seeded tenants against brute force oracles, 99 guards broken on purpose ([docs/msp.md](docs/msp.md#entra-conditional-access-intune-and-defender-for-endpoint-baseline)).

---

## File server (NAS) lab: shares by group, snapshots and a proven restore

`nas-lab/` is a Samba file server in one container: shares opened by group (finance, all staff, read only policies, IT), a recycle folder per user, dated snapshots with hard links and a checksum manifest, a backup check that fails on a missing, old, half written or damaged snapshot, an off site copy of each snapshot to an S3 compatible bucket that is read back, checked and pulled back with owners kept, a restore that checks the snapshot before it touches live files, an access report read from the live server, and an offboarding step that disables the account, drops its groups and hands its files to a named person. 20 tests sign in over SMB the way a person's computer does; 21 deliberate breakages of its own rules, each turned a test red. One container and one disk, and the bucket is a stand-in object store in a second container, not a hosted cloud service and not a vendor appliance: [docs/nas-lab.md](docs/nas-lab.md).

---

## Testing

```bash
python -m pytest tests/ -q                # 9,146 passed, 117 skipped, 5 known limits marked
python tests/mutation_check.py            # all 300 hand matched guards; edits source, so use a copy
python tests/mutation_check_jobs.py       # the job pipeline's guards, run in a temporary copy
python tests/mutation_check_inventory.py  # 114 inventory guards, each broken on purpose; use a copy
python tests/mutation_check_fulfillment.py  # 182 portal guards (bank debit, invoices, roles, fulfilment); use a copy
python tests/mutation_check_msp.py         # the MSP connectors, records, ledger and backlog analysis: every guard broken on purpose; use a copy
pwsh -NoProfile -File msp-powershell/tests/Invoke-Tests.ps1   # 922 Pester tests of the PowerShell module and the pure parts of the Windows Server builder
python tests/mutation_check_msp_powershell.py   # 446 module and lab guards, each broken on purpose; use a copy
./msp-powershell/lab/Invoke-WindowsLab.ps1 -Phase All   # the Windows lab: builds the VM, then the VM tests (local only, [docs/windows-lab.md](docs/windows-lab.md))
python tests/mutation_check_policy_baseline.py  # 62 policy baseline guards, each broken on purpose; use a copy
python tests/mutation_check_nas_lab.py     # 21 file server lab guards, each broken on purpose in a temporary copy (needs Docker)
python tests/mutation_check_commerce_tools.py  # 236 guards for the Klaviyo, ClickUp, 17TRACK, Meta, Shopify profile, Dropbox and Google Docs code, each broken on purpose; use a copy
python live_check.py                      # against the real store
cd web && npm test                        # 240 tests, 11 need the S3 stand-in ([docs/web-reports.md](docs/web-reports.md))
cd web && npm run build && npx playwright test    # 21 browser tests in Chromium, Firefox and WebKit
cd web && node scripts/mutation_check.mjs # 158 guards broken one at a time; use a copy
```

Run dates, outputs, skips and the 2,779 syntax tree mutants: [docs/TESTING.md](docs/TESTING.md).

**Load test.** A k6 run of the dashboard's read paths against the real API and Postgres found that `select max(synced_at)` on every `/api/kpis` call, and the `/api/runs` sync log, each read a tenant's whole history; two indexes ([030](migrations/030_read_path_indexes.sql)) cut the database's execution time of the same load by about three quarters and raised requests per second by 13 to 37 percent, on one machine with generated data. Method, numbers and limits: [docs/load-testing.md](docs/load-testing.md), [runs](docs/test-runs/2026-12-09-load-test-before-after-summary.txt).

---

Open items, in the order I would do them: [docs/roadmap.md](docs/roadmap.md).
