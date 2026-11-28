# MSP service desk and endpoint connectors

An MSP (managed service provider) keeps its tickets in a PSA such as ConnectWise Manage or Autotask and its endpoints in an RMM such as NinjaOne. These connectors read those systems into the hub, and the backlog analysis ranks what an automation backlog is ordered by. What each one was written from, and what its sources leave unstated, is in [MSP_SOURCES.md](MSP_SOURCES.md).

**Honest limits, first.** None of the three vendors has a live account here. Every connector was written from published documentation (ConnectWise: third party descriptions, because its own developer documentation needs a login that refuses a free mailbox address) and tested against a stand-in server on 127.0.0.1. None has run against a live ConnectWise, Autotask or NinjaOne tenant, and nothing here says it has.

## ConnectWise Manage (PSA)

`app/connectors/connectwise.py` reads service tickets and time entries into four daily figures (migration 025) and, for the analysis, into ticket and time records.

| Key | Meaning |
|---|---|
| `cw_tickets_opened` | tickets created that day (UTC day of `_info.dateEntered`) |
| `cw_tickets_closed` | tickets closed that day (UTC day of `closedDate`) |
| `cw_resolution_goals_missed` | tickets whose resolution goal fell on that day and were resolved after it, or are still unresolved when the sync ran (restated by every sync) |
| `cw_time_seconds` | technician time worked that day, in whole seconds |

- Authenticates with the company id and an API member's public and private key (`Authorization: Basic base64(company+publicKey:privateKey)`) and the integration's `clientId`.
- Pages forward-only at 1,000 and follows the `Link` header's `next` URL as given, never off the host or outside the API path.
- Sends no `conditions` or `fields` of its own: the grammar is on no saved page. It reads the lists in full and cuts them to the window; `ticket_conditions` and `time_conditions` pass an operator's own through unchanged.
- States no rate limit, because none of its sources does: it retries a 429 and a 5xx with a bound and hands a long wait to the sync runner.
- The schema says the SLA times in the ticket list may not be current for an active ticket, so `refresh_open_sla=True` re-reads each open ticket by id.

```bash
CONNECTWISE_API_URL=https://na.myconnectwise.net/v4_6_release/apis/3.0 CONNECTWISE_COMPANY_ID=... CONNECTWISE_PUBLIC_KEY=... \
CONNECTWISE_PRIVATE_KEY=... CONNECTWISE_CLIENT_ID=... \
python scripts/sync_connectwise.py --tenant <tenant uuid> --connection <connection uuid> [--ledger tickets.jsonl]
```

## Autotask PSA

`app/connectors/autotask.py` reads tickets and time entries into four daily figures (migration 026) and into records. Written from Autotask's public developer help, saved in [vendor-contract/autotask/](vendor-contract/autotask/).

| Key | Meaning |
|---|---|
| `at_tickets_opened` | tickets created that day (UTC day of `createDate`) |
| `at_tickets_closed` | tickets completed that day (UTC day of `completedDate`) |
| `at_resolution_goals_missed` | tickets whose resolution goal fell on that day and were resolved after it, or are still unresolved when the sync ran (restated by every sync) |
| `at_time_seconds` | technician time worked that day, in whole seconds |

- Asks for the user's zone first (no credential sent), then sends `Username`, `Secret` and `APIIntegrationcode` only to an `autotask.net` API address.
- Queries 500 at a time with `IncludeFields` (the rich text fields are never read) and follows `nextPageUrl` as given, never off the API.
- Reads `ThresholdInformation` once and stops before a call when fewer than 200 of the hour's 10,000 requests are left; sends one request at a time.
- A ticket is closed when it has a `completedDate`: the picklist value for "Complete" is on no saved page. The resolution goal is `resolvedDueDateTime` unless `resolution_due_field="dueDateTime"`.
- A goal missed is counted on the goal's day whenever the ticket was finished, so the ticket query includes tickets whose goal falls in the window as well as the open backlog.

```bash
AUTOTASK_USERNAME=api@example.com AUTOTASK_SECRET=... AUTOTASK_INTEGRATION_CODE=... python scripts/sync_autotask.py --tenant <tenant uuid> --connection <connection uuid> [--ledger tickets.jsonl]
```

## NinjaOne (RMM)

`app/connectors/ninjaone.py` reads devices and active alerts into four figures (migration 027) and into records. Written from NinjaOne's public API documentation, saved in [vendor-contract/ninjaone/](vendor-contract/ninjaone/).

| Key | Meaning |
|---|---|
| `nj_devices` | devices listed when the sync ran (a gauge, written on the window's last day) |
| `nj_devices_offline` | the same, for devices whose `offline` is true (a gauge) |
| `nj_alerts_active` | active alerts when the sync ran (a gauge) |
| `nj_alerts_created` | active alerts whose `createTime` falls on that day (a count for each day of the window) |

- Signs in as the app (client credentials, the `monitoring` scope), renews the token a minute before it expires and on a 401, once, behind a lock.
- Reads devices by `after` until a page is empty, and refuses ids that do not rise. The alert list is one answer: the OpenAPI file gives it no paging.
- The timestamp unit is a required setting (`epoch_unit`): NinjaOne's own file uses seconds for some fields and milliseconds for others and says nothing for `createTime`. Check one alert, then set it.
- Only ACTIVE alerts are listed, so an alert reset before the sync is never seen, and the three gauges cannot be restated for a past day.

```bash
NINJAONE_CLIENT_ID=... NINJAONE_CLIENT_SECRET=... NINJAONE_EPOCH_UNIT=seconds python scripts/sync_ninjaone.py --tenant <tenant uuid> --connection <connection uuid> [--ledger devices.jsonl]
```

## The backlog analysis

`scripts/msp_backlog.py analyze` reads the ledgers the three sync scripts write with `--ledger` (one JSON line per ticket, time entry, device or alert, in one vocabulary whatever the vendor), merges them, and ranks the three things an automation backlog is ordered by. It reads files only and calls no vendor; `app/msp/analysis.py` holds the arithmetic, and the same ledger always gives the same report.

```bash
python scripts/sync_connectwise.py --tenant <tenant> --connection <connection> --ledger cw.jsonl      # likewise sync_autotask.py and sync_ninjaone.py
python scripts/msp_backlog.py analyze cw.jsonl at.jsonl nj.jsonl [--as-of 2026-11-29T12:00:00Z] [--window-days 30] [--horizon-hours 4] [--top 10] [--format markdown|json] [--out report.md]
python scripts/msp_backlog.py sample --seed 7 --out sample.jsonl                                      # a GENERATED ledger, no client data
```

| What | How it is measured |
|---|---|
| **Ticket drivers** | The tickets opened in the window, grouped by category, issue type and a normalised title (lower case, every run of digits one `#`, so "Disk space low on SRV-042" and "disk space low on srv-17" are one driver). A **repeat** is a ticket after the first for the same company in its group; a ticket with no company is never a repeat. Ranked by repeats, then tickets, then name; also by category and issue type with each one's share of all tickets opened. |
| **Alert drivers** | The active alerts grouped by source type and source name, with the devices behind them and the **repeats** (alerts beyond the first that one device raised from the same source), and the devices that raised most. Only active alerts exist in NinjaOne's list, so this describes what is still open. |
| **SLA risk** | The tickets **open at `--as-of`** (not closed and not resolved by then; so an old ledger can be judged at an earlier time) sorted by their resolution goal: `breached` (the goal is before as_of), `at_risk` (it falls inside the horizon, 4 hours by default), `ok`, or `no_goal` (the vendor gave none, which is never called fine). Grouped by category and priority, ranked by breached, then at risk, then open, with the first responses overdue and the oldest open ticket in whole hours; also the tickets finished in the window that finished after their goal, and opened against finished per category. |
| **Technician touch time** | The window's time entries spread over the category of the ticket each was worked on (matched by vendor and ticket number), with the technicians under each category, tickets touched, the mean seconds per ticket (rounded down) and the ticket that took most. Time on no ticket, and time on a ticket the ledger does not hold, is reported as its own total and never spread over the categories. |

A window is half open on UTC days; a percentage is a whole number rounded down. "At risk" is a count of open tickets near their goal, not a forecast: the analysis has no arrival or staffing model and does not weigh one priority above another, because the order of a priority is on no saved vendor page. The report ends with what it cannot see, written from the vendors present (ConnectWise's list goals may be stale for open tickets, Autotask's closed means completed, NinjaOne's alerts are active ones only).

[msp-backlog-sample.md](msp-backlog-sample.md) is the output over a generated world (`sample --seed 7`, 400 tickets, 710 time entries, 45 alerts, 30 devices; made-up companies, technicians and titles), with the top 5 of each ranking.

## Tests

```bash
python -m pytest tests/test_connectwise_connector.py tests/test_autotask_connector.py tests/test_ninjaone_connector.py tests/test_msp_records.py -q    # the connectors against their stand-ins, the records and the ledger, no database
python -m pytest tests/test_msp_analysis.py tests/test_msp_backlog_cli.py -q                    # the analysis against a brute force oracle, the command line, and the path from three stand-ins to a report
python -m pytest tests/test_msp_sync_db.py -q                                         # through the sync runner into Postgres (docker compose up -d)
python tests/mutation_check_msp.py --only autotask                                    # guards broken one at a time (also connectwise, ninjaone, common, records, ledger, analysis); edits source, so use a copy
```

Each refusal test runs a positive control first (the same call without the defect succeeds). The connector file also runs 40 seeded worlds against a brute force oracle that shares no code with the connector: random tickets and time entries across window edges, time zone offsets, page sizes and transient faults, and every daily figure must match.

## The PowerShell module

`msp-powershell/MspAutomation` is a PowerShell 7 module for the MSP side of automation: REST helpers for NinjaOne and ConnectWise Manage, an alert remediation runbook, and ticket auto-triage. Comment based help, `-WhatIf` and `-Confirm` on every function that writes, typed parameters, strict mode, and PSScriptAnalyzer clean. Written from the same public documentation as the connectors and tested against the stand-in servers, never a live tenant ([sources](MSP_SOURCES.md#the-powershell-modules-calls-connectwise-writes-ninjaone-alerts)).

**Honest limits, first.** The Windows executor (`Invoke-MspWindowsAction`: clear temp files, restart an allowlisted service, reset DNS, resync time) is written and documented and has never run: the CI runner is Linux and no Windows machine under an RMM was used. What runs in the tests is the decision logic, the verification, the ConnectWise and NinjaOne calls, and the executor's refusals (an action that is not one of four, a service off the allowlist, a platform that is not Windows). The runbook takes the executor as a parameter and the tests pass a fake one that clears the alert on the stand-in when the test says the fix works.

| Function | What it does |
|---|---|
| `Connect-NinjaOne`, `Get-NinjaAlert` | OAuth client credentials (the `monitoring` scope, token kept as a SecureString, renewed a minute before expiry and once on a 401); lists active alerts, narrowed by source type, device or uid |
| `Connect-ConnectWise`, `Get-ConnectWiseTicket` | Basic `company+publicKey:privateKey` plus the `clientId` header, checked with one `GET /system/info`; reads tickets by id or all of them by forward-only paging, following `Link` only on the API's own host and path |
| `New-ConnectWiseTicket`, `Update-ConnectWiseTicket`, `Add-ConnectWiseTicketNote` | create a ticket with a priority and first note, patch priority or board, add a note; each supports `-WhatIf` |
| `Resolve-MspRemediationAction` | from the rules table alone: the first matching rule decides, then it is refused for `high-risk`, `device-offline`, `node-class` or `service-not-allowlisted`, else `Run` |
| `Invoke-MspAlertRemediation` | for each active alert: decide, run the injected executor, re-read the alert list up to three times, and open or update a ticket only when the alert is still there or never had an action |
| `Invoke-MspWindowsAction` | the real executor (Windows only, not run here) |
| `Invoke-MspTicketTriage` | category, priority, route, client tier and device names for a ticket; `-Apply` patches the ticket and adds a note |

All HTTP goes through one function: a 429, 500, 502, 503 or 504 and a refused connection are tried again up to four attempts in all, waiting the server's `Retry-After` (seconds or an HTTP date) or a doubling delay, and a wait over 60 seconds is thrown, not slept. An error message carries the status and the API's name, never a header, a body or a token.

**The runbook's rules** (`MspAutomation/data/remediation_rules.json`, read by both the module and the Python oracle):

- One alert gets at most one automatic attempt however often the runbook is scheduled: an open ticket whose summary starts with `[NJ <first 8 characters of the alert uid>]` turns a `Run` into `already-ticketed`.
- A run makes at most `maxActionsPerRun` (25) automatic actions; the rest become tickets with the reason `action-budget`.
- A fix is verified by the alert leaving NinjaOne's active list, never by what the executor reports; a fixed alert opens no ticket.
- A ticket's priority comes from the alert's severity, one level more urgent after a failed attempt; an existing ticket is raised only when the new priority is more urgent.
- A reboot is a rule marked high risk and is never run.

**The triage rules** (`triage_rules.json`): the category with the most keywords present (a tie goes to the one listed first, none is the fallback and `NeedsHuman`), the base level moved by urgent and calm words and by the client tier (platinum one level more urgent, bronze one less), held between 1 and 4 and never below a category's minimum (Security is at least level 2); a platinum client at level 2 or better goes to the priority desk.

Every category, keyword, tier, shift and the mapping from a NinjaOne source type to a fault are this module's own choices: no vendor page states them.

### Tests

```bash
python -m pytest tests/test_connectwise_fake_writes.py -q                        # the stand-in's write routes (19 tests)
pwsh -NoProfile -File msp-powershell/tests/Invoke-Tests.ps1                       # 208 Pester 5 tests: the clients, retries, the runbook, triage, the module's shape
pwsh -NoProfile -File msp-powershell/Invoke-Analysis.ps1                          # PSScriptAnalyzer over the module and the tests, every default rule
python tests/mutation_check_msp_powershell.py                                     # 79 guards broken one at a time; edits source, so use a copy
```

The Pester files start the existing Python stand-ins as one process (`tests/msp_standin_server.py`) and seed and read it over a control port. The remediation test replays 25 seeded random worlds (4 to 12 alerts each, every rule and every refusal, executors that fix, fail or throw, tickets already open or closed) and the triage test 25 seeded worlds of 60 tickets, each checked against `tests/msp_powershell_oracle.py`, a second implementation that reads the same rules files and shares no code with the module (it walks characters and compares token slices where the module uses a regular expression). A final test in each file asserts that the worlds reached every outcome, reason, category, tier and route, so the comparison cannot pass empty. Every refusal runs a positive control first. The mutation check names, for each broken guard, a test that must be among the failures; the platform check of the real executor is guarded by a test that is skipped on Windows, so that mutant is reported as skipped there and killed by the Linux job.

CI: [`.github/workflows/msp-automation.yml`](../.github/workflows/msp-automation.yml), Linux only, only when these files change, never on a schedule. Saved runs: [docs/test-runs/](test-runs/).

## Entra Conditional Access and Intune baseline

`app/policy_baseline/` reads a tenant's Conditional Access policies and Intune device compliance policies from Microsoft Graph (read only), compares them with a baseline file and reports the drift per tenant. It is written from 14 Microsoft pages saved in [vendor-contract/graph-policy/](vendor-contract/graph-policy/README.md), which also lists what those pages leave unstated, and tested against a stand-in Graph server (`tests/graph_policy_fake.py`) written from the same pages. It has never run against a Microsoft tenant and nothing in it signs in to one: each tenant's access token comes from an environment variable.

```bash
ACME_GRAPH_TOKEN=... python scripts/policy_baseline.py check --tenants docs/policy-baseline/tenants.sample.json --baseline docs/policy-baseline/baseline.sample.json [--format table|json] [--page-size 100]
```

The baseline file ([sample](policy-baseline/baseline.sample.json)) lists the break glass accounts (users, groups and the roles they hold), the role ids that count as administrators, the exclusions a policy may carry, which Conditional Access items to check, and for each Intune platform the settings that must hold. The items:

| Item | Passes when |
|---|---|
| `mfa_for_admins` | an enabled policy requires MFA (`mfa`, or an authentication strength whose `requirementsSatisfied` is `mfa`) for every administrator role of the baseline, for all applications |
| `block_legacy_auth` | an enabled policy for everyone and all applications blocks clients of type `exchangeActiveSync` and `other` |
| `require_compliant_device` | an enabled policy for everyone and all applications requires `compliantDevice` |
| `break_glass_excluded` | every enabled policy that restricts sign-in and could reach the break glass accounts excludes them (Microsoft's emergency access page: report-only policies need no exclusion) |
| `intune.<platform>` | a compliance policy of that platform meets every baseline setting (a boolean equal, a number within `min` and `max`) |

A policy only "requires" a control when the grant operator makes it unavoidable: with `OR`, `mfa` beside `compliantDevice` is not MFA required, and `block` beside `mfa` with `OR` lets the user in. The code works this out by reasoning over the controls; the oracle tries every subset of them. A candidate that is not enforced (`disabled`, or report-only) or excludes someone the baseline does not allow is reported as `weak` with its defects (`state:...`, `excludes:<ids>`, `users-not-all`, `apps-not-all`, `roles-not-covered:<ids>`); no candidate is `missing`; an Intune policy that returned none of the baseline settings is `unreadable` (the saved list examples show only the base fields). The output is a plain table (or JSON) with the closest policy named. Exit 0 no drift, 1 drift, 2 a damaged file or a missing token variable, 3 a tenant that could not be read (the others are still reported).

The reader follows `@odata.nextLink` as the paging page says, only on the same host and under `/v1.0/`, refuses a policy returned twice or a link given twice, retries a 429 after its `Retry-After` and a 5xx with a bound, and hands a wait longer than 30 seconds back as an error for that tenant. No limit is assumed for these collections: the throttling page gives none.

**Not done:** assignment of a compliance policy is not checked; Entra roles are compared by id, so a baseline needs the tenant's role template ids; there is no function for this in the PowerShell module.

### Tests

```bash
python -m pytest tests/test_policy_baseline.py tests/test_policy_graph_client.py tests/test_policy_baseline_cli.py -q    # 107 tests
python tests/mutation_check_policy_baseline.py                                                                          # 62 guards broken one at a time; edits source, so use a copy
```

`test_policy_baseline.py` checks the grant control algebra against every subset of controls for both operators, the worked examples (each defect with a positive control), and 300 seeded random tenants against `tests/policy_oracle.py`, with an assertion that every status and defect kind appeared. `test_policy_graph_client.py` reads 60 seeded worlds (page sizes, empty pages that still carry a link, scripted 429 and 5xx answers) from the stand-in and requires every policy once, in order, with the waits exactly the `Retry-After` figures; it also covers the refusals (a link off the host or path, a loop, a repeat, a refused token that is never quoted, a wait over the cap). `test_policy_baseline_cli.py` runs the command line against the stand-in with several tenants, including a refused one.
