# Features in detail

*These sections were moved out of the README to keep it short; the README lists each one in a line with a link here.*

## Ad platforms, business systems and the ad spend view

Google Ads, TikTok, Square, QuickBooks, Shopmonkey and Salesforce are written from the vendors' public documentation and ran against stand-in servers. Salesforce adds a lead matcher ([docs/salesforce.md](salesforce.md)). `app/report/adspend.py` puts Google Ads, Meta and TikTok side by side. Limits: [docs/ad-spend.md](ad-spend.md).

- **Meta ad creatives.** `scripts/meta_creatives.py` writes a CSV and a JSON file with every ad's copy, destination links, video source and permalink, shareable preview link and post link across campaigns. Built from Meta's pages and run only against a stand-in server. 389 tests, 74 breakages each caught: [docs/meta-creatives.md](meta-creatives.md).

---

## First party event tracking

Besides reading vendors, the hub collects its own events. `sdk/` is a small browser SDK (TypeScript, no dependencies, about 14 KB unminified): nothing is stored or sent before consent, the page path goes without its query string, utm values and ad click ids are read from the landing URL, and events are queued, batched and retried with backoff. `POST /api/events` takes a batch with a write only key (the new `collector` role, which can add events to its own tenant and read nothing), checks each event on its own, stores each event id once, and works out the channel at ingest. Four reports read what was stored: attribution (first touch, last touch and linear over a 30 day window, the credit always adding up to the purchase), a funnel, churn by first channel and revenue per person. Tenant isolation is the same row level security as every other table. Run against Postgres as the request role, and the SDK was driven under Node with the real `fetch`; no browser page has loaded it. Attribution here is rule based, not causal. The rules, the limits and the run are in [docs/events.md](events.md); the 34 deliberate breakages are in [docs/test-runs/2026-12-12-events-tests.txt](test-runs/2026-12-12-events-tests.txt).

---

## Grounded catalogue copy

`app/ai/catalog_copy.py` is an LLM copywriter for product meta descriptions that refuses to publish a number it was not given: `verify_grounded` rejects any row whose figures are not in the product facts. Against a live model it invented nothing with the rule. 30 tests and four mutation guards: [docs/catalogue-copy.md](catalogue-copy.md).

---

## Competitor price watch

`app/price_watch/` reads competitor pages in Chromium (Playwright). It matches them to the catalogue (an uncertain match waits for a person), reports where a competitor's landed price beats ours without breaking a floor, and syncs person-approved prices to Shopify and Zoho Inventory. Tested against stand-in pages and vendor servers written from the vendors' [documentation](vendor-contract/README.md). Details: [docs/price-watch.md](price-watch.md).

---

## Job pipeline

An hourly n8n workflow pulls ten job data vendors, normalises and dedupes them, archives the raw JSON, embeds each new job into Qdrant and scores a tailored resume and cover letter that refuses any claim the applicant's facts do not hold. A form filler types a field only at 0.95 confidence; the rest go to a review queue, and the answer resumes the run.

Run against stand-ins, real Redis, Qdrant, RabbitMQ, Postgres and n8n ([output](test-runs/2027-01-02-job-pipeline-n8n.txt)), with the embeddings and a chat model live ([output](test-runs/2026-11-17-job-pipeline-live.txt)). Not pointed at a vendor account or an employer's application form. [Details](job-pipeline.md), [vendors](job-vendors.md).

---

## Prepaid wallet and billing ledger

`app/billing/` is a prepaid wallet with a double-entry ledger in integer minor units under forced row level security: an unbalanced transaction cannot commit and a wallet cannot go below zero. Top-ups (card, or a hosted Stripe Checkout session), refunds, subscriptions and a signed webhook receiver run through a Stripe provider interface (the official SDK against stripe-mock), with an idempotency key on every money command: [docs/billing.md](billing.md). A marketplace layer, Stripe Connect, adds Express accounts, destination charges with a platform fee, transfers and reversals to providers, and payouts as the connected account, run against stripe-mock: [Stripe Connect for a marketplace](billing.md#stripe-connect-for-a-marketplace).

- **Ordering portal.** Python, FastAPI, asyncpg and Postgres row level security: Stripe bank debit (ACH) and invoices run against stripe-mock, a partner fulfilment connector with signed status events and a hash chained audit log run against a stand-in partner, and a four role access matrix enforced in the API and in the database. 368 tests, 182 breakages each caught: [bank debit and invoices](billing.md#bank-debit-ach-invoices-and-commissions), [fulfilment](fulfillment.md), [roles](access-matrix.md).

- **Stripe webhooks: refunds, disputes and cancellations.** `POST /api/billing/webhooks/stripe` checks the `Stripe-Signature` header (the timestamp window and the v1 HMAC over the raw body) before it reads anything, claims each event id once in the same Postgres transaction that applies it, and handles `charge.refunded`, `charge.dispute.created`, `charge.dispute.closed` and `customer.subscription.deleted`: a refund reverses only the newly refunded part, a dispute holds the disputed credit out of the wallet and a win returns it or a loss writes it off, and a cancellation ends the subscription for good. An event that arrives before the payment it depends on is held and applied when the payment is, one that can never apply is dead-lettered with a notice, and every attempt leaves an append-only audit row. Run against stripe-mock and against events built from Stripe's documented shapes and signed with its scheme; a Stripe test sandbox has since delivered `payment_intent.succeeded` to the deployed endpoint, which booked it. 42 new tests (25 of them seeded worlds of late, repeated and reordered events) and 21 deliberate breakages each caught: [receiver](billing.md#the-webhook-receiver), [guards](test-runs/2026-12-01-stripe-webhook-mutation.txt).

---

## Orchestration: Asana, Linear, Azure DevOps, approval gates and a spend throttle

`app/orchestration/` turns a pipeline failure log into one deduplicated Asana task, Linear issue or Azure DevOps Boards work item (a repeat comments, a closed ticket is reopened, a lost answer never becomes a second ticket), receives Asana webhooks (the `X-Hook-Secret` handshake, `X-Hook-Signature` checked over the raw body, one claim per event, a dead letter and a hash chained audit trail) and Linear webhooks (`Linear-Signature` over the raw body and a one minute timestamp window), holds a release behind an Azure DevOps Environment approval and audits that the requester cannot approve their own run, blocks a run whose measured numbers drifted, and decides allow, cap or pause for an agent budget from an Azure Cost Management style export.

**Jira.** The same flow files the failure as a Bug card in a Jira Cloud project's backlog (REST API v3, plain text turned into Atlassian Document Format), finds it again by label, reopens a Done card through the project's own workflow transitions, and receives Jira's `X-Hub-Signature` webhooks, handling each delivery once. It is written from Atlassian's documentation and OpenAPI document and tested against a stand-in server, not run against a Jira site: 56 tests and 22 deliberate breakages, each caught ([details](orchestration.md#the-jira-integration)).

**What was real:** the Asana client, a real webhook handshake and signed event, and the whole failure to ticket flow ran against a free Asana account ([run](test-runs/2026-12-01-asana-live.txt)), an Asana Rule fired on a ticket the flow added ([run](test-runs/2026-12-01-asana-rule.txt)), and the Linear client, three signed webhook deliveries and the same flow ran against a free Linear workspace ([run](test-runs/2026-12-01-linear-live.txt)). **What was not:** a free Azure DevOps organization could not be made because the sign up asks for an Azure subscription, so the Azure DevOps client and `devops/azure-pipelines.yml` ran only against a stand-in server and a schema check; the spend throttle read a generated export, and no Azure subscription is held. 1,715 tests and 165 deliberate breakages (Jira's included), each caught: [docs/orchestration.md](orchestration.md), [sources](ORCHESTRATION_SOURCES.md), [Not tested](orchestration.md#not-tested).

---

## Order shipped to tracking, customer event and task: Klaviyo, ClickUp, 17TRACK, Meta, Shopify, Dropbox and Google Docs

`app/orchestration/` also holds four more vendor clients and one flow that ties three of them. `klaviyo.py` records events (retried after a lost answer only when the event carries a `unique_id`, which the vendor uses to drop a repeat), upserts profiles and adds them to lists in chunks of 1000, with the `revision` header on every call. `clickup.py` creates, updates and comments on tasks, finds a task by its tag before it creates one (the create call has no idempotency key), waits for the `X-RateLimit-Reset` time on a 429, and checks `X-Signature` over the raw bytes of a webhook delivery with one handling per `{webhook_id}:{history_item_id}`. `track17.py` registers tracking numbers 40 at a time, counts "already registered" as success, sorts every rejection into a class (bad format, carrier not detected, quota, key) and receives the `TRACKING_UPDATED` push after checking its `sign` header. `meta_ads_write.py` creates a campaign paused and capped, pauses it, sets or lifts a spend cap, and moves an ad set's daily budget by at most a set step and never past a ceiling. `ship_flow.py` runs order shipped, 17TRACK register, Klaviyo `Order Shipped` event and ClickUp task as three steps that each guard against a repeat, so a run that stopped half way is just run again (a corrected number or address is a new customer event, even when the answer to the first one was lost), and turns a Delivered or Exception push into a customer event, a completed task or a raised priority. A parcel whose carrier 17TRACK cannot tell asks for the carrier's code: typing the carrier's name in that box searches 17TRACK's published carrier list (`carriers.py`, read when asked and kept for a day) and picking a match fills the code in.

**What was real:** one read-only call to a ClickUp workspace I own, which confirmed the auth header ([run](test-runs/2026-12-10-clickup-live-read.txt)). The Klaviyo client's profile upsert and list add later ran on a free Klaviyo [test account](klaviyo-test-account.md); its event call, and the 17TRACK and Meta clients, ran against stand-in servers written from each vendor's saved pages ([sources](COMMERCE_TOOLS_SOURCES.md)). 94 tests, with seeded random worlds that inject faults on all three servers and then count what each service ended up holding ([run](test-runs/2026-12-10-commerce-tools-pytest.txt)), and 88 deliberate breakages, each caught ([run](test-runs/2026-12-10-commerce-tools-mutation.txt)).

`meta_page_comments.py` reads a Page's posts and comments, and replies, hides or deletes by keyword and intent rules, with a review queue for what a person must read, a ledger that stops a repeat reply (a reply whose answer was lost is looked for before anything is resent) and a `feed` webhook receiver that checks `X-Hub-Signature-256` over the raw bytes and takes each comment once. `meta_ad_rank.py` ranks ads by return on ad spend in integers, labels each winner, learning, hold or dead, and writes a dry run plan (pause a dead ad, raise a winner's ad set budget one bounded step) that `apply_plan` carries out once, with an audit row each; building it found that the first run's budget step computed 15 percent of 100 as 114 in floats, now exact. `shopify_risk.py` builds a customer profile (orders, refunds, disputes, chargebacks, Shopify's own order risk) from the Admin GraphQL API with no personal fields. `dispute_desk.py` sits on its disputes read: a queue of the disputes that need a response ranked by evidence deadline, a checklist of evidence per dispute reason set against what the order holds, and counts by status and reason with the win rate and the money at stake per currency (the status, type and reason values come from the enum pages saved beside the object pages). `dropbox.py` uploads in one request or an upload session and checks the content hash after, reuses an existing shared link, follows a folder by cursor and receives the change webhook. `google_docs.py` appends headings and text with UTF-16 index arithmetic and a revision guard, reads the document back and exports it to PDF. **What was real:** customers and orders from a real Shopify development store ([run](test-runs/2026-12-10-shopify-risk-live-read.txt)), and a scratch Google document created, appended to, read back, exported and moved to the trash ([run](test-runs/2026-12-10-google-docs-live.txt)). **What was not:** no Meta account was used (Dropbox was run later, see Operations below), and the Shopify Payments disputes, the desk included, ran on a stand-in because the store holds none. 636 new tests, and the harness now holds 252 deliberate breakages, each caught ([sources](COMMERCE_TOOLS_SOURCES.md)).

---

## Operations: the tools that act

The Operations page in `web/` (`/operations`) and the routes in `app/api/automations.py` run those clients for a tenant. An admin connects each tool there; the credential is checked with the vendor where it offers a harmless read, stored encrypted and never sent back. Shipments, receipts, ads, comments and disputes are kept in Postgres under the same forced row level security as the figures. Run the app with `CREDENTIAL_KEYS` set and apply every file in `migrations/`.

| What | How it starts | What a person does |
|---|---|---|
| Shipments (17TRACK; ClickUp and Klaviyo optional) | A Shopify `fulfillments/create` or `fulfillments/update` webhook, or `POST /api/shipments` | Reads status, customer told and task; the 17TRACK and ClickUp webhooks keep them current, and the clock retries a run that stopped |
| Erasing a customer | Shopify's `customers/redact` and `shop/redact`, or Remove on a shipment | Takes the email off the order and out of what the run kept; order and tracking numbers stay. `customers/data_request` is recorded and listed with the store's messages, and answering it is the merchant's |
| Receipts (Textract, Dropbox optional) | An upload, or a file dropped in the watched Dropbox folder (its webhook, and every 5 minutes) | Confirms a receipt whose figures do not add up, or that has the payee, date and total of one already listed (a second photo of it); each can be downloaded again, and is filed by month |
| Disputes (the connected Shopify store) | A first read by a person, then every 6 hours | Sees what is due, what the evidence still lacks, and adds facts. An item reads Held only when the thing itself was given; a typed date or count is shown as noted, and the order confirmation, refund record and messages stay listed as still needed. Nothing is submitted to Shopify |
| Ad plan (Meta) | A person, or once a day when asked | Reads the plan and applies it, creates a paused capped campaign, pauses, resumes or caps |
| Page comments (Meta) | Meta's webhook, a sweep, every 10 minutes | Replies, hides, deletes or leaves each queued comment; one left, or hidden and shown again, can be put back, and one gone, hidden or already answered on Facebook leaves the queue at the next read; the newest written are listed first |

**Connecting Dropbox.** Make an app at dropbox.com/developers/apps, turn on `files.metadata.read`, `files.content.read`, `files.content.write` and, for shared links, `sharing.read` and `sharing.write`, then paste its app key, app secret and the code shown after Allow at `https://www.dropbox.com/oauth2/authorize?client_id=APP_KEY&response_type=code&token_access_type=offline`. The code is traded for a refresh token, so the folder keeps being read after an access token runs out. A connection that holds only an access token works for about four hours, and the page says so. This path was run on a real Dropbox account ([run record](test-runs/2027-01-01-dropbox-live.txt)).

**What tries again by itself.** A receipt Dropbox did not take, or made no link for, is kept and tried again after 1, 5, 15, 60 and 180 minutes, then every six hours, until it is filed or removed. Shipments are tried by the clock and stop after eight tries, saying so. A reply, hide, delete or show-again a person presses is never repeated by itself; a typed reply that did not go stays in the box.

**Nothing changes a customer's account without a confirm.** Applying a plan, creating or changing a campaign and answering a comment describe the write unless the request says `confirm: true`, and ad writes need an admin key. Automatic comment answering is off until a person turns it on with a confirm. A plan older than 48 hours, or one with a newer plan, is refused.

**ServiceM8 and ServiceTitan** are platforms like the others: connect one on `POST /api/platforms/{platform}/connections` and jobs opened and completed per day are synced into the figures. ServiceTitan's `createdOn` and `completedOn` field names were not confirmed on a page read.

**Settings.** `PUBLIC_URL` is this server's https address; with it and a ClickUp workspace id the hub registers ClickUp's webhook itself. The 17TRACK, Dropbox and Meta webhook addresses are shown on the page and are entered at the vendor. The Shopify subscription script adds the two fulfillment topics, which need the `read_fulfillments` scope. An operator can point a client at another address with `TRACK17_BASE_URL`, `KLAVIYO_BASE_URL`, `CLICKUP_BASE_URL`, `DROPBOX_API_URL`, `DROPBOX_CONTENT_URL`, `TEXTRACT_ENDPOINT`, `META_ADS_BASE_URL`, `META_PAGE_BASE_URL`, `SERVICEM8_BASE_URL`, `SERVICETITAN_API_URL` and `SERVICETITAN_AUTH_URL`.

**Built and tested against** stand-in servers written from each vendor's documentation: `tests/test_automations_db.py` starts the app with uvicorn on real Postgres and drives every flow above over HTTP, webhooks and their signatures included. The shipping path was also run with a Shopify development store's own signed fulfillment webhook, a free ClickUp list and its webhook and a free Klaviyo account, with the 17TRACK stand-in sending the delivery ([run record](test-runs/2026-12-30-ship-flow-live.txt)).

---

## Monthly report

`scripts/monthly_report.py --month 2026-10 --tenant <uuid>` turns one month of stored snapshots into a PowerPoint deck: seven slides for a store, up to ten with a website, ads and search. The narrative is a fixed template; a model's text is used only if every figure in it is computed.
**The monthly run.** `POST /api/reports/monthly` builds the same deck byte for byte and says whether it was delivered, so a rerun sends nothing. [The n8n workflow](../n8n/monthly_report.workflow.json) calls it for each tenant at 13:00 UTC on the first of the month; ([output](test-runs/2026-10-26-n8n.txt)). `--drive-folder <id>` uploads the deck to Google Drive ([detail](drive-delivery.md)). [Method and limits](MONTHLY_REPORT.md).

**Monthly email.** On the Reports page an account chooses an address and a day, and `scripts/send_monthly_reports.py`, run once a day, mails last month's deck when it is due and not yet delivered ([setup](MONTHLY_REPORT.md#monthly-email-from-the-hub)).

**A month on screen, and who may get in.** The dashboard shows the last 7, 30 or 90 days or one calendar month beside the month before it, and the client portal shows a month by day as a chart and a table. The Access page (`/access`, an admin key) makes and revokes keys, connects a Shopify store with its Admin API token (stored encrypted, so the API needs `CREDENTIAL_KEYS`), replaces that token or disconnects the store (saved figures are kept) and adds a client account (the API needs `AGENCY_KEY`, at least 16 characters, and whoever adds the client types it). A browser keeps each key it has accepted, so changing client is one choice and signing out forgets them all. A credential replaced or a tool connected again keeps the server address and other plain settings already held, so a new key alone is enough.

**A half filled form is not lost.** Words typed into a form that makes something (a post, a text, an agreement or stop request, a sender, a signing request, a shipment, a receipt, an ad campaign) are kept for the tab and the key they were typed under, so a look at another page or a reload loses nothing. A password is never kept, a chosen file is asked for again by name, and signing out forgets it all.


---

## Report export from the dashboard

The Reports page in `web/` (Next.js App Router, strict TypeScript, Tailwind CSS 4, shadcn/ui) exports a tenant's month as CSV, Excel or PDF through its own request route (`/api/calls`) with Zod checks. An optional AI summary passes a code guard that refuses any figure not in the data. Tested on real Postgres and a free Neon project ([detail](web-reports.md#the-neon-run)): 156 tests, 12 browser tests, 76 deliberate breakages each caught.

---

## Inventory planning

![The Inventory page on the plan stored from the development store: two shortages, a purchase order draft for a supplier and the start of the planning table](inventory.png)

`app/inventory/` reads **Shopify inventory levels per product variant** and keeps them as dated snapshots in Postgres for each tenant under forced row level security, beside the order lines sold. It works out a **stockout-adjusted forecast**: the daily sales velocity of each SKU and variant is the units sold over the days it was on sale, so ten days with an empty shelf do not read as demand falling. From the supplier's lead time and the variation in demand it gives **days of cover, a reorder point and safety stock**, and a suggested order in whole packs. A dated promotion factor a person enters lifts the forecast. Variants are ranked into ABC classes by sales contribution and labelled an **all-time best seller, a rising best seller or a slow mover**. Each shortage raises one alert, once. The `/inventory` page is the **inventory dashboard with exception alerts** and writes a **supplier purchase order draft** for each supplier as CSV, Excel or a Google Sheets paste copied to the clipboard.

Run against the owner's Shopify development store, read only: 38 variants and 28 order lines, with five variants and 25 test orders made for the run and removed after it. Lead times and promotions are supplied as inputs, and the stockout adjustment is shown on a constructed history ([the run](test-runs/2026-11-24-inventory-planning-dev-store.txt)).

**Purchase order tracking.** A store's first plan is made from the page: it reads the stock and takes each supplier's lead time there. A receipt typed wrongly can be taken back off its line. An order is made from the plan's draft and moves through draft, ordered, confirmed, shipped, partly received, received or cancelled by a transition table the database enforces. What is still on order counts as inbound stock, so an order that lands in time raises no shortage and no second order ([rules and limits](inventory-planning.md#purchase-order-tracking)).

**Shipment report.** `scripts/shipment_report.py` reads a shipments CSV (tracking numbers with 17TRACK's status words) and lists what to chase, each parcel with the carrier's problem, never scanned, stuck with no event for days, or late against its promise, then each carrier's median and 90th percentile transit days from delivered parcels with the open ones past their promise printed beside them, and what each carrier cost in shipping (total and average per parcel, in whole minor units, one currency per file). Run on twelve invented shipments; the file is the input, so nothing reads a carrier live ([rules and limits](inventory-planning.md#shipment-report-what-to-chase-and-how-each-carrier-performs)).

**Excel model with live formulas.** `inventory_plan.py workbook`, or the page's download, writes Inputs, Plan (supplier lookup, cover, safety stock, reorder point, order and shortage flag as formulas), Classes (`COUNTIFS`, `SUMIFS`), Scenario (before and after the promotion factor), **Pivot** (a pivot style summary by supplier and class, built from `SUMIFS` and `COUNTIFS` because openpyxl cannot write a native pivot table) and **Lookup** (a SKU search box and a table of every variant, each figure a `VLOOKUP` into Plan, with the supplier's lead time and minimum order `VLOOKUP`ed from Inputs). Each computed cell, the Pivot cells and every `VLOOKUP` result is recalculated in LibreOffice and compared with the Python plan, and a one unit change in an input fails the check ([run](test-runs/2026-11-24-inventory-orders-and-workbook.txt), [how](inventory-planning.md#the-plan-workbook)).

A worked example, the formulas, the rule for a day with no snapshot and the limits (seasonality is out of scope): [docs/inventory-planning.md](inventory-planning.md#a-worked-example).

---

## Local SEO audit and competitor page teardown

Two standard library tools in `app/seo/`, run from `scripts/` and tested on fixture files with no network ([detail](local-seo-and-page-teardown.md)).

**`scripts/local_seo_audit.py`** audits a local business from files: **Google Business Profile completeness** (a weighted checklist and what is missing or thin), **NAP consistency** of the name, address and phone across the profile, the site and a citations list (formatting differences kept apart from real mismatches), and **review velocity** over 30, 90 and 365 days from a review dates CSV, with a fix first list. **`scripts/page_teardown.py`** tears down one public landing page: headline and ad copy style, calls to act, forms and fields, hidden attribution fields, lead capture steps and tracking pixels, loaded politely (robots.txt first, one page, no JavaScript) or read from a saved file.
---

## Power BI report

![Power BI Desktop, Sales and ads page: cards, daily net sales with a seven day average, ad spend by month, a month table](powerbi/sales-and-ads.png)

`powerbi/` holds a Power BI report over the same snapshot tables: a five table star schema, 27 DAX measures, two pages and 18 visuals, on sample figures. `powerbi/check_model.py` runs the measures against 56 figures worked out from the CSV files: all match, and one dollar changed in the data fails six. The `.pbip` project adds two row level security roles, a drill through page and a phone layout, and `powerbi/check_project.py` tests the roles in Desktop with 17 checks, all passing. [Details](powerbi.md).

`powerbi/paginated/` holds a paginated statement over the same files (`MonthlyStatement.rdlc`): a summary table, then every day grouped by month with a page break between months, a header row that repeats on each page, a total row per month, page numbers and a bookmark per month, rendered to a 7 page PDF with the Report Viewer engine. `check_paginated.py` reads the PDF back and compares 34 figures with the CSV files; one dollar changed in a day fails three. [Details](powerbi.md#a-paginated-report).

`sqlserver/` holds the same figures as T-SQL on SQL Server 2022 in Docker: typed tables with keys and checks, a load procedure that holds bad rows back in a quarantine table with the reason, a daily table the report views read, window-function views and a data checks list. `sqlserver/check_sqlserver.py` compares the views with the same 56 figures: all match, one dollar changed in a day fails six, and seven bad rows are all held back. [Details](sqlserver.md).

---

## Subdomain client portals and e-signatures

A Next.js proxy reads the Host header and rewrites a one label subdomain to an internal route; a key opens a portal only when its tenant's row carries that host's slug. A client reads a month's figures there, downloads the report and finds the documents to sign. 16 tests, 14 live HTTP checks, 8 breakages caught: [docs/portals.md](portals.md).

**E-signatures.** A client reads a document's SHA-256 and a versioned consent text, types their full name and signs once, from a link the agency makes on its Signing page; the record links into a hash chained, append only audit log, and `verify` names the row or byte that changed. 228 tests over 50 seeded worlds and 66 guards, each caught. A tamper-evident record, not a certified e-signature service, not legal advice: [docs/esign.md](esign.md).

---

## Change detection on a daily file

`app/changes.py` loads one day of about 400,000 carriers, finds the few that changed with one hash compare, keeps every change in history and raises each alert once behind a UNIQUE key. Measured on 2026-10-24 (sample data): a 400,200 row day took 9.89 s and raised 2,371 events; the same file again raised 0. Method and limits: [docs/change-detection.md](change-detection.md).

---

## Lakehouse: PySpark and Delta Lake

`lakehouse/` is a medallion pipeline over the hub's own daily figures, on open source Spark 4.1 and Delta Lake 4.3 on one machine. The Spark code never ran on Databricks; the same layers written as SQL did, on a Free Edition workspace ([run](databricks)). 68 tests; 24 of 24 breakages caught. [Details and limits](lakehouse.md), [runbook](../lakehouse/RUNBOOK.md).

---

## Analytics engineering

`analytics-engineering/`: a dbt Core project (4 marts, 66 tests) run on Postgres and on a free BigQuery project, a Cube semantic layer, a local model answering 32 questions with Cube queries (85 of 96 trials right), a reconciliation that catches a planted variance, an OpenMetadata glossary, a Looker Studio report and Slack alerts, and a separate incremental dbt model with a test against a full refresh, on sample data written for the project. [Results and limits](analytics-engineering.md).

A second dbt project in the same folder covers an invented aquatics company (a swim school, lifeguard staffing and pool service on one customer table) with 10 marts and 121 tests, and a scenario that onboards a second company from its config file alone and proves the two are isolated: [aquatics mart](aquatics-mart.md), [second company onboarding](second-company-onboarding.md).

---

## MSP automation: a PowerShell module and an Entra policy baseline

`msp-powershell/MspAutomation` is a PowerShell 7 module: NinjaOne, ConnectWise and Microsoft Graph REST helpers, an alert remediation runbook that opens a ticket only when the alert did not clear, ticket auto-triage, patch orchestration (an approval policy, maintenance windows per client tier, success proved from the pending list and the history, a ticket only on failure), user onboarding and offboarding through Graph with a completion report that counts only what it read back, rollback for each, inventory drift between NinjaOne and ConnectWise with an optional fix, a read-only ransomware triage of a file tree (encrypted files by signature and entropy, double extensions, ransom notes, the burst of changes, the last clean time to restore from and the five containment steps), an inbox rule audit through Graph `messageRules` that rates forwarding, redirect, delete and hidden folder rules and a switch that turns one rule off and reads it back, and a run log with an automation report (success rate, ticket reduction, an estimate of minutes saved that is labelled an assumption, service levels, Prometheus text). 1,058 Pester tests (seeded random worlds checked against Python oracles that read the same rules files, and random file trees checked against an in-test count), PSScriptAnalyzer clean, 463 guards broken on purpose. Written from the vendors' public documentation, each page saved with a note of what it leaves unstated, and tested against stand-in servers written from the same pages, never a live tenant. The Windows executor ran for real on a Windows Server 2022 Evaluation machine built further down (not under a NinjaOne agent), and that first run found and fixed two defects ([docs/msp.md](msp.md#the-powershell-module), [runbooks](msp-runbooks.md)).

`msp-powershell/lab/` builds a Windows Server 2022 Evaluation machine from one script, on a Windows 11 PC with no administrator rights (QEMU with the Windows Hypervisor Platform, an unattended install from a generated answer file, PowerShell remoting over HTTPS), and promotes it to the domain controller of a new forest. It then builds and reads back Active Directory DNS records and a reverse zone, a DHCP scope authorized in Active Directory with options, an exclusion and a reservation, an OU tree with four GPOs and the domain password and lockout policy (checked on the domain controller after `gpupdate /force`),
and ten users and four groups from a CSV with a drift check and an undo; a Recovery phase damages one protected system file and repairs it with `sfc /scanfile` from the component store (SHA256 read back equal to the original), then reads the store with `DISM /ScanHealth`, after a first run that damaged the store's own copy too and could not be repaired; then it runs the module's Windows executor and the alert remediation runbook inside it, with a reading of the machine before and after each action. 125 tests read the state back from the machine; the parts that need no Windows run in the Linux CI job. One domain controller and no second machine: no domain member, no replication partner, no DHCP lease, no time source for `resync-time`, an evaluation licence ([docs/windows-lab.md](windows-lab.md)).

**Active Directory migration** (`msp-powershell/lab/guest/AdMigration.Lib.ps1`, run on that machine by `Invoke-WindowsLab.ps1 -Phase Migration`): users and their security group memberships move from a legacy OU into a target OU of the same domain from a YAML or CSV mapping, with the account name and user principal name renamed. A dry run lists every planned move and every conflict (a name or principal name that is taken, a missing target OU or group) and changes nothing; the apply journals each step, and its report counts an account only after reading it back from Active Directory; the undo returns only what the journal names. On that machine, 7 of 10 accounts moved and read back Verified while 3 conflicts were listed and left alone, then 10 of 10 after the conflicts were cleared, and the undo restored 9 and skipped 1 that somebody else had moved. 92 Linux tests against an in-memory directory (40 seeded worlds in which migrating and undoing must leave the directory as it started), 84 deliberate breakages each turn a test red, and 13 more tests read the guest.
Not tested on: a migration between two domains or forests (the forest built here has one domain), SID history, password migration, replication or Entra ID sync ([docs/windows-lab.md](windows-lab.md#active-directory-migration)).

`kestra/msp_ticket_triage.yml` is a Kestra flow that reads the open ConnectWise Manage tickets with no priority, sets Priority 2 on those whose summary matches an urgent word and Priority 3 on the rest with a JSON Patch, and leaves an internal note saying why. It has an input for the base address and the urgent words, secrets read from the environment, retries on every call, a failure handler and a 15 minute schedule that ships disabled. `kestra/run_flow_test.py` starts a real Kestra server in Docker next to the ConnectWise stand-in, checks the flow with Kestra's own validator, runs it, reads the stand-in's write log (four tickets patched and noted, the already prioritised one left alone) and runs it again to check the second run writes nothing ([saved run](test-runs/2026-12-15-kestra-flow.txt)). The ConnectWise side is a stand-in written from the vendor's published API pages, never a live tenant.

`app/policy_baseline/` reads Conditional Access, Intune compliance and Microsoft Defender for Endpoint policies from Microsoft Graph and reports drift from a baseline file per tenant: MFA for admins, legacy authentication blocked, a compliant device required, a break glass exclusion on every enabled policy that could lock the accounts out, report-only versus enabled, an assigned EDR policy, antivirus settings by definition id. Written from 26 saved Microsoft pages and tested against a stand-in Graph server, never a live tenant: 150 tests, 700 seeded tenants against brute force oracles, 99 guards broken on purpose ([docs/msp.md](msp.md#entra-conditional-access-intune-and-defender-for-endpoint-baseline)).

---

## MSP help desk clients: HaloPSA, Hudu and Yeastar, with an OpenClaw turn

`app/msp/halopsa.py`, `hudu.py` and `yeastar.py` are HaloPSA, Hudu and Yeastar P-Series PBX clients, each written from the vendor's documentation and run only against a stand-in server on 127.0.0.1 written from the same pages (`app/msp/fakes.py`), never a live account. The HaloPSA client takes a token with client credentials, pages the open tickets and updates a ticket's priority or status, always with its id, because a post without one creates a ticket. The Hudu client sends the `x-api-key` header and reads companies, assets and articles page by page until an empty one, and refuses a record that belongs to another company. The Yeastar client takes a token, reads extensions and call records, treats a non-zero `errcode` inside a 200 answer as a failure and asks for a new token once when it has expired. Hudu's full API reference sits inside each customer's instance, so its response envelopes and field names come from Hudu's own Python client.

`app/msp/desk.py` joins them: each open ticket gets the client's Hudu assets and articles (matched by company name) and the caller's extension and last call (matched by email address). A match that is missing or not unique is left empty and named in `gaps`. 56 tests, and 29 deliberate breakages of the sign in, paging, error handling and join, each turned a test red (29 of 29 caught on 2026-12-25, `tests/mutation_check_msp_desk.py`).

`app/msp/mcp_server.py` offers that join and the priority change as two MCP tools. One OpenClaw agent turn ran locally on 2026-12-25 with a custom skill and those tools against the stand-ins: the agent read the skill, built the callback list and raised one ticket from priority 3 to 2, which the stand-in recorded ([config, skill and run steps](../openclaw/README.md), [saved run](test-runs/2026-12-25-openclaw-msp-turn.txt)). It was one turn on one hosted model, not an evaluation of how often the agent gets it right.

---

## File server (NAS) lab: shares by group, snapshots and a proven restore

`nas-lab/` is a Samba file server in one container: shares opened by group (finance, all staff, read only policies, IT), a recycle folder per user, dated snapshots with hard links and a checksum manifest, a backup check that fails on a missing, old, half written or damaged snapshot, an off site copy of each snapshot to an S3 compatible bucket that is read back, checked and pulled back with owners kept, a restore that checks the snapshot before it touches live files, an access report read from the live server, and an offboarding step that disables the account, drops its groups and hands its files to a named person. 20 tests sign in over SMB the way a person's computer does; 21 deliberate breakages of its own rules, each turned a test red. One container and one disk, and the bucket is a stand-in object store in a second container, not a hosted cloud service and not a vendor appliance: [docs/nas-lab.md](nas-lab.md).

---

## Disaster recovery lab: protection groups in bulk and an iSCSI failover drill

`dr-lab/Invoke-VpgFactory.ps1` (PowerShell 7) builds disaster recovery protection groups from a CSV through a replication manager's REST API and checks them afterwards: a plan that names every conflict and changes nothing, an apply that creates the clean rows and counts a group only after reading it back, a readiness assessment (RPO over target, no or old or failed failover test, short journal, machines in no group), failover tests for the groups that are due, and an as-built document with a runbook per group. It is tested against `zvm_standin.py`, a stand-in manager whose paths follow the public ZertoApiWrapper module's calls and whose limits are its own rules; it never ran against a real Zerto Virtual Manager. 20 tests, including 120 groups at once, and 30 deliberate breakages, each turned a test red. `dr-lab/iscsi/` is an Ansible playbook that sets up a production and a replica iSCSI target with `tgt` (a second run changes nothing) and a drill run from the initiator side over iSCSI: replicate, compare, a failover test on an overlay that leaves the replica untouched, then a live failover; 6 breakages of it, each turned the drill red. No hypervisor, no Hyper-V or vCenter host, no second array: [docs/dr-lab.md](dr-lab.md).

---

## SMS platform pieces: segments, SMPP, A2P 10DLC and a rate limited dispatcher

`app/smsgate/` is an SMS platform inside the hub. `segments.py` counts GSM 03.38 and UCS-2 segments, including the extension table and emoji. `smpp.py` is an SMPP 3.4 codec and transceiver client with a request window, joined messages through the `sar_*` TLVs, delivery receipts, keepalive in both directions and a distinct answer for throttled, refused and unknown outcomes. `tendlc.py` holds A2P 10DLC brand and campaign limits, consent, opt outs that hold for every number of the campaign, quiet hours in the recipient's time zone and a daily segment cap, and says why a send was refused. `dispatch.py` is an idempotent queue with least cost routing, a token bucket per provider, failover, backoff with jitter, a circuit breaker, a dead letter state and receipt handling. `service.py` joins them to the product: a Postgres outbox with row level security, the dashboard's Texting page, STOP and HELP answered within seconds, and the prepaid wallet charged per segment and refunded for what never left. Written from the SMPP 3.4 specification and Twilio's A2P 10DLC pages and tested against a stand-in SMSC, with end to end tests of the app, the database and the SMPP session together. Setup and the ten million messages a month arithmetic are in [docs/sms-platform.md](sms-platform.md).

---

## Publishing to Bluesky and Pinterest

The dashboard's Publish page (`app/api/social.py`, `app/social/service.py`, `migrations/052_social.sql`) connects a Bluesky handle with an app password or a Pinterest app with its refresh token, checking the details with the network before anything is kept, and encrypts them like every other credential. The box counts a Bluesky post as Bluesky does (an emoji is one character) and says how far over it is, and an address written with www. goes out as a link. A post goes now or at a picked time, and one still waiting can be edited or cancelled; a save made from an old screen is refused. The server's clock claims what is due, so two workers never send one post, a lost answer is recorded as unknown and never resent, and a Pinterest refresh token that rotates is saved each time. Written from docs.bsky.app and developers.pinterest.com; `tests/test_social_publishing.py` checks the two clients and `tests/test_social_db.py` runs the app, the database and HTTP stand-ins together.

---

## Limits on one access key

The Access page can make a key that stops working after a chosen day, takes no file downloads, or sees monthly reports only from a chosen month (`migrations/053_key_limits.sql`). The last day ends at midnight where it was chosen (`migrations/081_api_key_zone.sql`; a key made through the API without `time_zone` ends by UTC), and a key that takes no files can neither sign nor decline a document. The role still says what kind of person holds it; `app/access_rules.py` puts these limits through the attribute rules in `app/abac.py`, on sign in and on the report deck, the planning workbook and signed documents.

---

## KYC vendor connector: signed requests, applicants and a webhook receiver (Sumsub)

`kyc/` is a standard library connector for an identity verification vendor, written from Sumsub's public documentation saved on 2026-12-18 in [docs/vendor-contract/sumsub](vendor-contract/sumsub/README.md). The client signs each request with an HMAC-SHA256 over timestamp, method, path with query and the exact body, and signs again on every retry; it creates an applicant for a verification level, finds one by its own `externalUserId` (a repeated create returns the existing applicant) and reads the review status. The receiver checks the webhook digest over the raw bytes in constant time before it parses anything, ignores test and sandbox events, keeps an unreadable body as a dead letter holding only a hash and a size, and applies each delivery once, in order, inside the same transaction that claims it. 109 tests, including a run through the real client against a stand-in server and a parallel delivery test; 25 deliberate breakages of its own guards, each turned a test red (25 of 25 caught on 2026-12-18). Never run against a Sumsub account: the only server it has met is a stand-in written from the same pages, and the 409 answer for a repeated `externalUserId` is an assumption the pages do not settle. Business verification (KYB), documents and AML screening calls are not built: [kyc/README.md](../kyc/README.md).

---

## Field service and ERP billing checks: Jobber, ERPNext and NetSuite

`app/orchestration/jobber.py`, `erpnext.py` and `netsuite.py` read jobs, orders and invoices: Jobber over GraphQL with cursor paging and the THROTTLED answer waited out, ERPNext over the Frappe REST API with token authentication, NetSuite with SuiteQL over SuiteTalk REST with `Prefer: transient` and offset paging. `app/orchestration/invoice_check.py` holds the checks a tester runs when billing looks wrong: a completed job with no invoice, a completed sales order not fully billed, and an invoice whose total or balance does not match the estimate, the approved change orders, the deposit and the payments. `python scripts/billing_check.py jobber|erpnext|netsuite` prints the findings. The tests run against stand-in servers in `app/connectors/fsm_erp_fake.py`, with seeded random worlds that mix page sizes, throttling and broken records. Written from the vendors' public documentation (saved in `docs/vendor-contract/`) and never run against a Jobber, ERPNext or NetSuite account. The Jobber field names and the NetSuite transaction columns are marked unverified in the module docstrings.

## Field service clients and receipt reading: ServiceM8, ServiceTitan and AWS Textract

`app/orchestration/servicem8.py`, `servicetitan.py` and `textract.py` are three standard library clients on the shared send loop in `app/orchestration/http.py`, each with a stand-in server in `app/connectors/`. The ServiceM8 client authenticates with an API key or an OAuth bearer token and refreshes an expired token once; it walks a collection with the `cursor` parameter and the `x-next-cursor` header, builds `$filter` expressions that refuse a quote character, refuses a cursor it has already seen, and reads the new record's id from `x-record-uuid`. A create that lost its answer is reported as an unknown outcome and never sent a second time. The ServiceTitan client takes a token with client credentials, sends the `ST-App-Key` header, pages a tenant's resources with `page` and `pageSize`, refetches a stale token once and refuses an empty page that still says there is more. The Textract client signs an `AnalyzeExpense` call with SigV4 (the test recomputes the signature and checks that the body, the region and the date are covered), retries a throttling answer through the shared loop and turns a bad signature into an authentication error. `reconcile` reads the receipt fields and checks that subtotal minus discount plus tax equals the total; it flags a savings line that repeats the discount (the case where 81.00 is printed for a total of 80.00) and any field read with low confidence. 128 tests, including 40 seeded random ServiceM8 and ServiceTitan worlds with injected faults and 60 seeded receipts; 21 deliberate breakages of its own guards, each turned a test red (21 of 21 caught on 2026-12-19). Written from the vendors' public documentation and tested against the stand-ins. ServiceM8 and ServiceTitan are connectable platforms, and Textract reads the receipts of [the Operations page](#operations-the-tools-that-act). The paging envelope of ServiceTitan and the ServiceM8 filter grammar beyond eq, ne, gt and lt are marked unverified in the module docstrings.

## Erasing a person who was texted

An admin key can erase a number (`POST /api/sms/recipients/erase`, or "Erase a person" under Who agreed). The texts to it and its replies are wiped, its agreements are removed and anything still waiting is not sent. A stop stays on record. Shopify's `customers/redact` does the same for the customer's phone number.
