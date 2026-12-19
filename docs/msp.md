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

`msp-powershell/MspAutomation` is a PowerShell 7 module for the MSP side of automation: REST helpers for NinjaOne, ConnectWise Manage and Microsoft Graph, an alert remediation runbook, patch orchestration with an approval policy and maintenance windows, user onboarding and offboarding with a completion report and rollback, inventory drift between the RMM and the PSA, ticket auto-triage, and a run log with an automation report. Comment based help, `-WhatIf` and `-Confirm` on every function that writes, typed parameters, strict mode, and PSScriptAnalyzer clean. Written from the same public documentation as the connectors and tested against stand-in servers, never a live tenant ([sources](MSP_SOURCES.md#the-powershell-modules-calls-connectwise-writes-ninjaone-alerts), [runbooks](msp-runbooks.md)).

**Honest limits, first.** The Windows executor (`Invoke-MspWindowsAction`: clear temp files, restart an allowlisted service, reset DNS, resync time) ran for real on one Windows Server 2022 Evaluation machine, a domain controller in a QEMU virtual machine ([docs/windows-lab.md](windows-lab.md)): restart-service on a running service, on a stopped one and through `-ComputerName`, clear-temp-files and reset-dns, each with a reading of the machine before and after, and the remediation runbook drove it against the stand-in NinjaOne and ConnectWise servers. resync-time ran only on a machine with no reachable time source, where it correctly reports that it did not resync; its success branch has not run. It has not run on a machine with a NinjaOne agent, and the CI runner is Linux, so CI runs only what needs no Windows: the decision logic, the verification, the ConnectWise and NinjaOne calls, and the executor's refusals and argument building. The first real run found two defects, both fixed and both pinned ([windows-lab.md](windows-lab.md#what-the-first-real-run-found)). In the Linux tests the runbook takes the executor as a parameter and a fake one clears the alert on the stand-in when the test says the fix works.

**What only a stand-in proves.** The Graph, patch and inventory functions were written from saved vendor pages (each folder under [vendor-contract/](vendor-contract/README.md) lists what its pages leave unstated) and run only against stand-in servers on 127.0.0.1 written from those same pages: they prove the module sends what the pages describe, decides as its rules files say and trusts only what it reads back, and they cannot prove a vendor accepts a request, answers an error the way a stand-in does, or returns the fields a page's example leaves out. No Microsoft, NinjaOne or ConnectWise account was used and no tenant was signed in to; a first real run belongs on a test client with `-WhatIf` first ([runbooks](msp-runbooks.md)).

| Function | What it does |
|---|---|
| `Connect-NinjaOne`, `Get-NinjaAlert` | OAuth client credentials (the `monitoring` scope, token kept as a SecureString, renewed a minute before expiry and once on a 401); lists active alerts, narrowed by source type, device or uid |
| `Connect-ConnectWise`, `Get-ConnectWiseTicket` | Basic `company+publicKey:privateKey` plus the `clientId` header, checked with one `GET /system/info`; reads tickets by id or all of them by forward-only paging, following `Link` only on the API's own host and path |
| `New-ConnectWiseTicket`, `Update-ConnectWiseTicket`, `Add-ConnectWiseTicketNote` | create a ticket with a priority and first note, patch priority or board, add a note; each supports `-WhatIf` |
| `Resolve-MspRemediationAction` | from the rules table alone: the first matching rule decides, then it is refused for `high-risk`, `device-offline`, `node-class` or `service-not-allowlisted`, else `Run` |
| `Invoke-MspAlertRemediation` | for each active alert: decide, run the injected executor, re-read the alert list up to three times, and open or update a ticket only when the alert is still there or never had an action |
| `Invoke-MspWindowsAction` | the real executor (Windows only; run for real in the [Windows lab](windows-lab.md), not in CI) |
| `Invoke-MspTicketTriage` | category, priority, route, client tier and device names for a ticket; `-Apply` patches the ticket and adds a note |
| `Connect-MspGraph`, `Get-MspGraphUser` | a Graph session from a token the caller holds (never signs in; host checked); reads one user with `$select` or pages through all of them, following `@odata.nextLink` only on its own host and under `/v1.0/` |
| `Invoke-MspUserOnboarding`, `Undo-MspUserOnboarding` | create the user, assign the role's licences by SKU, add its groups, set the manager, re-read every fact; roll back |
| `Invoke-MspUserOffboarding`, `Undo-MspUserOffboarding` | snapshot, block sign in, revoke sessions, remove direct licences and groups, re-read every fact; restore from the snapshot |
| `Get-NinjaDevice`, `Get-NinjaDevicePatch`, `Set-NinjaDeviceMaintenance`, `Clear-NinjaDeviceMaintenance` | devices (paged by `after`), a device's pending patches and installation history, a maintenance window and its cancellation read back |
| `Test-MspMaintenanceWindow`, `Resolve-MspPatchDecision` | whether an instant is inside a tier's window or a blackout and when the next window opens; what the approval policy does with each patch |
| `Invoke-MspPatchOrchestration`, `Undo-MspPatchMaintenance` | apply approved patches inside the window, verify from the pending list and the history, ticket only on failure; cancel a window left behind |
| `Get-ConnectWiseConfiguration`, `New-ConnectWiseConfiguration`, `Update-ConnectWiseConfiguration` | read (forward-only paging), create and patch a company configuration |
| `Compare-MspInventory`, `Undo-MspInventoryFix` | NinjaOne devices against ConnectWise configurations per client, an optional fix with a read back, and its undo |
| `Get-MspAutomationReport` | success rate, alerts auto-resolved against ticketed, failed attempts, a minutes estimate and the service levels, from the run log |
| `Invoke-MspRansomwareTriage` | reads a folder and reports encrypted files (signature mismatch plus high entropy), double extensions, ransom notes, the burst of changes and the last clean time to restore from, with the five containment steps; changes nothing |
| `Get-MspVeeamBackupHealth` | reads a Veeam Backup & Replication server through its REST API (version 1.3-rev3, GET only) and says whether each backup can be restored from today: restore points from `/api/v1/restorePoints` with `isCorruptedFilter` and `malwareStatusFilter`, backup job sessions from `/api/v1/sessions` with `typeFilter`, `resultFilter` and `createdAfterFilter`; Action for a stale, corrupted or flagged restore point, Review for a failed or warning session. Tested against an in memory stand in written from Veeam's reference for those endpoints, filters, paging and header; the fields it reads on an item are `id`, `name` and `creationTime`. No Veeam server was run and no restore was started |
| `Get-MspRetentionLabel`, `Get-MspEDiscoveryCase` | read-only Microsoft Purview checks through Graph: retention labels from `/security/labels/retentionLabels` (a delete under a year, a delete with no retention period, a forever hold that also deletes, regulatory records and unused labels noted) and eDiscovery cases from `/security/cases/ediscoveryCases` with each case's `legalHolds` and `custodians` (an active case with no hold, holds all switched off, a hold in error, a closed case that still holds). Tested against an in memory Graph written from Microsoft's pages for those resources; no real tenant was reached. Needs `RecordsManagement.Read.All` and `eDiscovery.Read.All` |
| `Get-MspInboxRuleFinding`, `Set-MspInboxRuleEnabled` | rates a mailbox's inbox rules (forward or redirect outside the domain, permanent delete, hidden folders) from Graph `messageRules`; switches one rule off or on with `isEnabled` and reads it back |

All HTTP goes through one function: a 429, 500, 502, 503 or 504 and a refused connection are tried again up to four attempts in all, waiting the server's `Retry-After` (seconds or an HTTP date) or a doubling delay, and a wait over 60 seconds is thrown, not slept. An error message carries the status and the API's name, never a header, a body or a token.

**The runbook's rules** (`MspAutomation/data/remediation_rules.json`, read by both the module and the Python oracle):

- One alert gets at most one automatic attempt however often the runbook is scheduled: an open ticket whose summary starts with `[NJ <first 8 characters of the alert uid>]` turns a `Run` into `already-ticketed`.
- A run makes at most `maxActionsPerRun` (25) automatic actions; the rest become tickets with the reason `action-budget`.
- A fix is verified by the alert leaving NinjaOne's active list, never by what the executor reports; a fixed alert opens no ticket.
- A ticket's priority comes from the alert's severity, one level more urgent after a failed attempt; an existing ticket is raised only when the new priority is more urgent.
- A reboot is a rule marked high risk and is never run.

**The triage rules** (`triage_rules.json`): the category with the most keywords present (a tie goes to the one listed first, none is the fallback and `NeedsHuman`), the base level moved by urgent and calm words and by the client tier (platinum one level more urgent, bronze one less), held between 1 and 4 and never below a category's minimum (Security is at least level 2); a platinum client at level 2 or better goes to the priority desk.

Every category, keyword, tier, shift and the mapping from a NinjaOne source type to a fault are this module's own choices: no vendor page states them.

### User onboarding and offboarding (Microsoft Graph)

`Connect-MspGraph` builds a session from a token the caller already holds (a SecureString; the module never signs in to Microsoft and none of the saved pages says how to get a token), on `graph.microsoft.com` or a host named with `-AllowedHost`, or on a loopback stand-in. `Invoke-MspUserOnboarding` creates the account with its usage location, assigns the role's licences by SKU part number (resolved with `GET /subscribedSkus`, free units checked first), adds the role's groups, sets the manager and then **re-reads every fact**; `Invoke-MspUserOffboarding` takes a snapshot, blocks sign in, revokes sessions, removes the direct licences and the groups and re-reads. The rules (roles, licences, groups, the offboarding order, groups kept, protected users) are in `data/onboarding_rules.json`, read by the module and by `tests/msp_oracle_lifecycle.py`.

- **A completion report that trusts only a read.** Each expected fact (`user-exists`, `account-enabled`, `usage-location`, `licence:<part>`, `group:<id>`, `manager`, `mailbox`; for an offboarding `account-blocked`, `sessions-revoked`, `licence-removed:<sku>`, `group-removed:<id>`, `inherited-licence-gone:<sku>`) is `Verified`, `Mismatch` or `Unreadable`, and the result is `Complete` only when every one is `Verified`. The user pages say `accountEnabled` and `assignedLicenses` are not returned unless `$select` names them, so every read selects them. A test makes a group add answer 204 and keep nobody, and another makes a revoke answer 200 without moving the time, and the report calls both not done.
- **Refusals before any write** (each with a positive control): `unknown-role`, `bad-usage-location`, `already-exists`, `manager-not-found`, `unknown-sku:<part>`, `no-free-licence:<part>`; an offboarding refuses a protected user (by name or id, any case) and a user that does not exist, and a user already blocked with nothing left is `Complete` with `already-offboarded` and no write.
- **Dynamic groups and mailboxes.** A member cannot be removed from a group with dynamic membership (the page says so), so that step is skipped and the offboarding is `Incomplete` with the group in `NotDone`. No saved Graph page says how to convert or hold a mailbox or how to clear a manager, so neither is done and `NotDone` says so.
- **Rollback.** `Undo-MspUserOnboarding` removes the groups and licences that run added and blocks the account (never deletes it); `-RollbackOnFailure` does it when a step fails. `Undo-MspUserOffboarding` restores from the snapshot: it re-enables the account and gives back the direct licences (with their disabled plans) and the static groups.

### Patch orchestration (NinjaOne)

`Invoke-MspPatchOrchestration` works device by device. **NinjaOne's saved API file has no route that approves or rejects a patch, none that reads a patch policy and none that uninstalls one, and its apply routes take no body**, so approval here is a **gate**: `data/patch_policy.json` says which patch types and severities the module allows (`auto`), holds for a person (`hold`) or never accepts (`blocked`, tried first), and anything that matches nothing is held. The module starts an apply only when every patch NinjaOne lists as APPROVED is one the policy allows (otherwise `HoldPolicy`, `approved-against-policy`, because an apply cannot leave one out); a patch the policy allows but NinjaOne has not approved is `awaiting-approval`, to be approved in NinjaOne. It then needs the client tier's **maintenance window** (days, start and end with a UTC offset, windows that cross midnight, per tier) and no **blackout** (a date range for some tiers or all, which wins over a window); outside, the result says when the next window opens. Inside, it sets NinjaOne's maintenance mode until the window ends, submits `POST /v2/device/{id}/patch/os/apply` (or `/software/apply`), re-reads the pending list up to `verifyAttempts` times, and calls it done only when no installable patch is pending **and** each is in the installation history as INSTALLED **and** nothing the policy did not allow was installed (`unexpected-install`). The window is always cancelled afterwards and read back.

- **A ticket only on failure.** `PatchFailed` (`install-failed`, `still-pending`, `not-confirmed`, `unexpected-install`, `apply-refused`, `apply-failed`, `maintenance-failed`) opens a ConnectWise ticket whose summary starts `[NJP <device id>]`, or adds a note to the device's open ticket; a hold, a wait, a skipped offline device and a success never touch ConnectWise.
- **Rollback.** `Undo-MspPatchMaintenance` cancels a maintenance window a run left behind and reads the device back. An installed patch cannot be undone from here.
- `Resolve-MspPatchDecision`, `Test-MspMaintenanceWindow`, `Get-NinjaDevice`, `Get-NinjaDevicePatch`, `Set-NinjaDeviceMaintenance` and `Clear-NinjaDeviceMaintenance` are the pieces, each usable on its own. The two writes need a session signed in with the `management` scope and refuse before sending otherwise.
- **Self-healing.** Alert remediation (above) and this patch run are the module's self-healing tasks for an RMM: both decide from a rules file, verify by re-reading and ticket only on failure. NinjaOne's saved file shows no call that deploys software, so there is none.

### Inventory drift (NinjaOne against ConnectWise)

`Compare-MspInventory` reads every NinjaOne device and every ConnectWise company configuration and reports, per client, `Ok`, `Missing`, `Mismatch` (with the fields), `Extra`, `Duplicate` and `Unmapped`, and with `-IncludeSoftware` the baseline software that is missing or forbidden. A device is matched to a configuration by exact uid (the configuration's `deviceIdentifier` holds the NinjaOne uid, this module's own convention). The field map, the value tables (`WINDOWS_SERVER` becomes `Windows Server`, `DECOMMISSIONED` becomes inactive), the name limit, the company and configuration type ids and the software baseline are in `data/inventory_mapping.json`, read by `tests/msp_oracle_inventory.py` too. `-Fix` (under `-WhatIf` and `-Confirm`) creates a missing configuration and patches the fixable differing fields, reads each back (`FixVerified`), never changes an extra, a duplicate or a company difference and never deletes; `Undo-MspInventoryFix` puts the old values back and deactivates what the fix created. A test makes a PATCH answer 200 and apply nothing, and the row is not reported fixed. This is how the PSA's configuration records (its documentation of a client's estate) are kept current from the RMM; no documentation system or billing system is connected.

### The run log and the automation report

`Invoke-MspAlertRemediation`, `Invoke-MspPatchOrchestration`, the onboarding, offboarding and undo functions and `Compare-MspInventory -Fix` take `-RunLog <file>` and append one JSON line per decision: time, run id, function, kind, target, action, result (`success`, `failure`, `ticketed`, `unchanged`, `skipped`, `refused`), reason and whether a ticket was opened or raised, and nothing else (every text is stripped of a credential, a secret assignment and control characters and cut to 300 characters; nothing is written under `-WhatIf`). `Get-MspAutomationReport` reads it:

| Figure | Definition |
|---|---|
| Success rate | successes over **attempts** (a record whose result is `success` or `failure`; a skip, a refusal and a ticket are decisions), whole percent rounded down |
| Ticket reduction | among alert records, auto-resolved (`success`) over auto-resolved plus those that ended in a ticket (`ticketed`, `failure`, `unchanged`) |
| Failed attempts | every `failure` with its target, action and reason, and the reasons counted |
| Minutes saved | the minutes in `data/time_saved.json` for each successful record's action, added up. **An assumption, not a measurement**: the file says so and the report repeats it, and an action the table does not price is named |
| Service levels | `data/slo.json`: success rate (95), rollback success (100) and auto-resolve (40) targets, each judged only with enough data (`minAttempts` 10 attempts; at least one rollback), otherwise `NoData`, never `Met` |

`-PrometheusPath` writes the same counts in the Prometheus text format (`msp_automation_attempts_total{kind,result}`, `msp_automation_success_rate_percent`, `msp_automation_alerts_total{outcome}`, `msp_automation_ticket_reduction_percent`, `msp_automation_minutes_saved_estimate`, `msp_automation_slo_met{slo}`), the way `app/obs.py` writes the hub's own `hub_http_requests_total`; a rate with no data is left out rather than written as zero. The targets in `slo.json` are figures the file states, not measurements.

Runbooks for every function, with a dry run, what to check and the undo, are in [msp-runbooks.md](msp-runbooks.md).

### Tests

```bash
python -m pytest tests/test_connectwise_fake_writes.py tests/test_connectwise_fake_configurations.py tests/test_ninjaone_fake_patching.py tests/test_graph_users_fake.py -q    # the stand-ins' routes (61 tests)
pwsh -NoProfile -File msp-powershell/tests/Invoke-Tests.ps1                       # 753 Pester 5 tests: the clients, retries, the runbook, triage, Graph, onboarding and offboarding, patching, inventory, the log and the report, the module's shape
pwsh -NoProfile -File msp-powershell/Invoke-Analysis.ps1                          # PSScriptAnalyzer over the module and the tests, every default rule
python tests/mutation_check_msp_powershell.py                                     # 305 guards broken one at a time; edits source, so use a copy
```

The Pester files start the Python stand-ins as one process (`tests/msp_standin_server.py`: NinjaOne, ConnectWise and a Microsoft Graph server for users) and seed and read it over a control port. Seeded random worlds are replayed against `tests/msp_powershell_oracle.py` and the `tests/msp_oracle_*.py` modules, second implementations that read the same rules files and share no code with the module: 25 remediation worlds and 25 triage worlds, 40 onboarding and 40 offboarding tenants (with the undo of each offboarding), 400 maintenance window instants checked one minute at a time and 60 patch fleets, 50 inventory estates (with fix and undo) and 40 run logs. A final test in each group asserts that the worlds reached every outcome, reason and kind, so a comparison cannot pass empty. Every refusal runs a positive control first. The mutation check names, for each broken guard, a test that must be among the failures; the platform check of the real executor is guarded by a test that is skipped on Windows, so that mutant is reported as skipped there and killed by the Linux job.

CI: [`.github/workflows/msp-automation.yml`](../.github/workflows/msp-automation.yml), Linux only, only when these files change, never on a schedule. Saved runs: [docs/test-runs/](test-runs/).

## Entra Conditional Access, Intune and Defender for Endpoint baseline

`app/policy_baseline/` reads a tenant's Conditional Access policies, Intune device compliance policies and Microsoft Defender for Endpoint policies from Microsoft Graph (read only), compares them with a baseline file and reports the drift per tenant. It is written from 26 Microsoft pages saved in [vendor-contract/graph-policy/](vendor-contract/graph-policy/README.md), which also lists what those pages leave unstated, and tested against a stand-in Graph server (`tests/graph_policy_fake.py`) written from the same pages. **Nothing ran against a live Microsoft tenant, and nothing in it signs in to one**: each tenant's access token comes from an environment variable.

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
| `defender.edr` | a settings catalog policy of the template family `endpointSecurityEndpointDetectionAndResponse` (the one that onboards devices to Defender for Endpoint) that is assigned (`isAssigned`); `weak` with `not-assigned`, `missing` when there is none |
| `defender.antivirus` | an assigned settings catalog policy of the family `endpointSecurityAntivirus` that holds every baseline setting, each named by its `settingDefinitionId` and compared with the value of its setting instance, nested children included; defects `<id>:not-set`, `<id>:duplicate`, `<id>:<value>` (a boolean, a whole number and a string only equal their own kind) and a collection never equals a value |
| `defender.legacy_atp` | a `windowsDefenderAdvancedThreatProtectionConfiguration` device configuration profile holding the baseline booleans (`allowSampleSharing`, `enableExpeditedTelemetryReporting`); `unreadable` when the list returned none of them |

A policy only "requires" a control when the grant operator makes it unavoidable: with `OR`, `mfa` beside `compliantDevice` is not MFA required, and `block` beside `mfa` with `OR` lets the user in. The code works this out by reasoning over the controls; the oracle tries every subset of them. A candidate that is not enforced (`disabled`, or report-only) or excludes someone the baseline does not allow is reported as `weak` with its defects (`state:...`, `excludes:<ids>`, `users-not-all`, `apps-not-all`, `roles-not-covered:<ids>`); no candidate is `missing`; an Intune policy that returned none of the baseline settings is `unreadable` (the saved list examples show only the base fields). The output is a plain table (or JSON) with the closest policy named. Exit 0 no drift, 1 drift, 2 a damaged file or a missing token variable, 3 a tenant that could not be read (the others are still reported).

The reader follows `@odata.nextLink` as the paging page says, only on the same host and under `/v1.0/`, refuses a policy returned twice or a link given twice, retries a 429 after its `Retry-After` and a 5xx with a bound, and hands a wait longer than 30 seconds back as an error for that tenant. No limit is assumed for these collections: the throttling page gives none.

The Defender items come from a `defender` section of the baseline file (`edr: true`, `antivirus`: setting definition id to the value it must hold, `legacy_atp`: property to boolean; [the sample](policy-baseline/baseline.sample.json) has all three). The reader makes three further calls, only the ones the baseline needs: `GET /v1.0/deviceManagement/configurationPolicies` (the settings catalog), `GET .../configurationPolicies/{id}/settings` for each antivirus policy (read one at a time, the id encoded as one path segment) and `GET /v1.0/deviceManagement/deviceConfigurations`. The settings catalog pages carry Microsoft's notice about Intune /beta APIs, so whether a tenant answers them on v1.0 is unstated: a 404 or a refusal there is reported as a `skipped` Defender line (`defender_skipped` in the JSON), never as drift, and the other items are still reported. **The setting definition ids and value strings in the sample are the author's own, from how Intune's settings catalog names such settings; no saved page lists them, so a tenant checks them against its own catalog before relying on the baseline.** Not done: onboarding of a device and per-device status are not read, assignment of a device configuration profile is not checked, and the Defender for Endpoint API (vulnerability remediation workflows) was not read or built.

**Not done:** assignment of a compliance policy is not checked; Entra roles are compared by id, so a baseline needs the tenant's role template ids; there is no function for this in the PowerShell module.

### Tests

```bash
python -m pytest tests/test_policy_baseline.py tests/test_policy_graph_client.py tests/test_policy_baseline_cli.py tests/test_policy_defender.py -q    # 150 tests
python tests/mutation_check_policy_baseline.py                                                                          # 99 guards broken one at a time; edits source, so use a copy
```

`test_policy_baseline.py` checks the grant control algebra against every subset of controls for both operators, the worked examples (each defect with a positive control), and 300 seeded random tenants against `tests/policy_oracle.py`, with an assertion that every status and defect kind appeared. `test_policy_graph_client.py` reads 60 seeded worlds (page sizes, empty pages that still carry a link, scripted 429 and 5xx answers) from the stand-in and requires every policy once, in order, with the waits exactly the `Retry-After` figures; it also covers the refusals (a link off the host or path, a loop, a repeat, a refused token that is never quoted, a wait over the cap). `test_policy_baseline_cli.py` runs the command line against the stand-in with several tenants, including a refused one.

`test_policy_defender.py` covers the `defender` section of the baseline file (every refusal with a positive control), a worked example for each item and defect, the Graph reader's three new calls against the stand-in (paging, only what the baseline asks for, the encoded policy id, 404 as "not available", 403, a next link off the host or looping, a 429 waited out), the report and the command line (a skipped Defender line is not drift), and 400 seeded random tenants against the brute force oracle in `tests/policy_oracle.py`, which walks the setting instances with an explicit stack and compares types with `type(x) is bool`, with an assertion that every status and defect kind appeared.
