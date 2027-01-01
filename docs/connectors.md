# Connectors and what each was tested against

*A Shopify store is connected under Access with an access token, or with a Dev Dashboard app's client ID and secret, which renews itself ([how](TOKEN_SOURCES.md#shopify)). Every other source is connected under Access, "Connect another platform", or with `POST /api/platforms/{platform}/connections`: the form is drawn from `app/connectors/registry.py`, the credential is checked against the platform before it is stored encrypted, and the hourly clock reads it. A server address a person types must be https and public; `ALLOW_PRIVATE_CONNECTOR_HOSTS=1` lifts that for a local run.*

*Moved out of the README to keep it short. The table says, for each source, whether it ran against a real account or a stand-in server written from the vendor's documentation.*

| Source | Built and tested against |
|---|---|
| Shopify | a real development store |
| Google Analytics 4 | a stand-in server ([sources](GA4_SOURCES.md)) |
| Meta Ads | a stand-in server ([sources](META_SOURCES.md)) |
| Meta ad creatives | a stand-in server ([sources](META_SOURCES.md#ad-creatives)) |
| Search Console | a stand-in server ([sources](GSC_SOURCES.md)) |
| Google Ads, TikTok Ads, Google Business Profile, Square, QuickBooks Online, Shopmonkey, Salesforce | a stand-in server each ([sources](AD_AND_BUSINESS_SOURCES.md)) |
| Harvest (time, budgets), Microsoft Graph (SharePoint, Teams, Excel) | a stand-in server each ([how](harvest-graph.md)) |
| Shopee Open Platform, Lazada Open Platform, TikTok Shop Partner API (orders per day: orders, cancellations, units, gross sales, refunds) | a stand-in server each, written from the vendors' saved documentation ([sources](MARKETPLACE_SOURCES.md), [field mapping](MARKETPLACE_FIELD_MAPPING.md), [run records](test-runs/)) |
| Amazon Selling Partner API (orders), Odoo 19 (confirmed sales orders) | Amazon: a stand-in server written from the vendor's documentation. Odoo: a stand-in and a real Odoo 19 server in Docker ([sources](COMMERCE_ERP_SOURCES.md), [Odoo run](test-runs/2026-12-05-odoo-live.txt)) |
| Autotask PSA (tickets, technician time) | a stand-in server written from the vendor's public documentation ([sources](MSP_SOURCES.md#autotask-psa)) |
| NinjaOne (RMM: devices, active alerts) | a stand-in server written from the vendor's public documentation ([sources](MSP_SOURCES.md#ninjaone-rmm)) |
| ConnectWise Manage (PSA: tickets, technician time) | a stand-in server written from third party descriptions of the API (not ConnectWise's own pages: its documentation needs a login that refuses a free email address) ([sources](MSP_SOURCES.md#connectwise-manage-psa)) |
| A fulfilment partner's order API (outbound) | a stand-in server ([contract](fulfillment.md)) |
| n8n | a real n8n 2.44.6 container, seven runs read node by node |
| Asana (tasks, comments, webhooks) | a real free Asana account for the client, the webhook handshake and the failure to ticket flow ([orchestration](orchestration.md)) |
| Linear (issues, comments, labels, webhooks) | a real free Linear workspace for the client, the failure to ticket flow and signed webhook deliveries ([orchestration](orchestration.md#the-linear-integration)) |
| Azure DevOps (Boards work items, approvals, build timeline) | a stand-in server only: written from Microsoft's saved pages, no organization was made ([orchestration](orchestration.md#what-ran-for-real-and-what-did-not)) |
| Klaviyo (profile upsert, list add, segment, flow and campaign draft) | a free Klaviyo test account connected to a Shopify development store ([run](klaviyo-test-account.md)) |
| Klaviyo events, ClickUp (tasks, comments, signed webhooks), 17TRACK (register, status webhook) and Meta Marketing API campaign writes | stand-in servers only, written from the vendors' saved pages ([sources](COMMERCE_TOOLS_SOURCES.md)); one read-only call to a ClickUp lab workspace confirmed the auth header |
| Meta Page comment automation and ad ranking, Shopify customer profiles with disputes and a dispute desk, Dropbox uploads and shared links, Google Docs writes | stand-in servers written from the vendors' saved pages; customers, orders and profiles read from a real Shopify development store (its disputes list came back empty, so a dispute that exists ran on the stand-in only); a real Google Docs and Drive run on a scratch document of mine ([run](test-runs/2026-12-10-google-docs-live.txt)); no Meta or Dropbox account was used ([sources](COMMERCE_TOOLS_SOURCES.md)) |

The dashboard front end is on Vercel (https://analytics-hub-pi.vercel.app).
| Xero Accounting API (sales invoices per day: count, total, open balance) | a stand-in server written from Xero's public pages |
