# Orchestration: Asana, Azure DevOps, a failure to ticket flow, approval and regression gates, and a spend throttle

`app/orchestration/` is the part of this repository that turns a pipeline failure into one deduplicated ticket in Asana or Azure DevOps Boards, holds a release behind a human approval, blocks a run whose measured numbers have drifted, and decides whether an agent's spend should be allowed, capped or paused. Every vendor call is written from the vendors' saved documentation ([sources](ORCHESTRATION_SOURCES.md)) and tested against stand-in servers. **What ran against a real service and what did not is the next section; read it first.**

## What ran for real, and what did not

| Piece | Ran against | Evidence |
|---|---|---|
| Asana client (me, create task, comment, update, list with paging) | A real free Asana account (a personal access token, the free Advanced trial that comes with it) | [run record](test-runs/2026-12-01-asana-live.txt), [screenshot of the project](test-runs/2026-12-01-asana-live-project.png) |
| Asana webhook handshake and signed delivery | The same account, with the receiver behind a Cloudflare quick tunnel: Asana POSTed the handshake, the receiver echoed `X-Hook-Secret`, and one real event (a task completed through the API) arrived signed, was verified and handled | same record, steps 2 and 5 |
| Failure to ticket on Asana | The same account: one task created, a repeat added a comment and no second task, a completed task was recorded closed by the real webhook event and the next failure reopened it, and a lost ledger found the task again by its fingerprint tag | same record, steps 3 to 7 |
| Asana Rule | The same account: one Rule built in Asana's own builder, fired by a task the flow added (Priority High in 2 seconds) and not fired by a repeat | [run](test-runs/2026-12-01-asana-rule.txt), [run history](test-runs/2026-12-01-asana-rule-run-history.png) |
| Azure DevOps client, approval gate audit, failure to Boards flow | **Stand-in server only.** A free Azure DevOps organization could not be made: the sign up page asks for an Azure subscription, which needs a card and a phone; the page reads "To create an Azure DevOps organization, you need to link it to an Azure subscription. We couldn't find any subscriptions you have access to" and its Continue button does nothing without one | tests, below |
| `devops/azure-pipelines.yml` | **Never run on Azure Pipelines.** Checked against Microsoft's published pipeline schema and against the scripts it calls | `tests/test_orch_pipeline_yaml.py` |
| Spend anomaly detector and throttle | A **generated** cost export only. No Azure subscription is held | [run record](test-runs/2026-12-01-spend-throttle-generated-export.txt) |
| Regression gate | Numbers measured on this PC; the failure path is shown with `--simulate-regression` | [run record](test-runs/2026-12-01-regression-gate.txt) |

## An Asana Rule on the ticket project

Asana has no create endpoint for Rules (the no code automations), so the one Rule here was built by hand in Asana's own builder on the project the tickets go to: trigger "Task is added to this project", action "Change Priority to High" (the project's Priority custom field). `scripts/asana_rule_check.py` then filed a new failure through the flow and read the task back every second: Priority was High after 2 seconds, the task's activity carried the line "Asana changed Priority to High", and the rule's Activity tab showed one completed run with one action and no AI credits used. The same script then set Priority to Low through the API and filed the same failure again: the flow added a comment, no task was added, and 20 seconds of reads showed Priority staying Low and the Activity tab still showing one run, so the Rule fires only for a task that is added, not for a repeat. Record: [run](test-runs/2026-12-01-asana-rule.txt), screenshots [builder](test-runs/2026-12-01-asana-rule-builder.png), [created](test-runs/2026-12-01-asana-rule-created.png), [last run](test-runs/2026-12-01-asana-rule-last-run.png), [run history](test-runs/2026-12-01-asana-rule-run-history.png).

The account is on a 14 day Advanced trial that began on 2026-12-01 with no card. Asana's saved pages say the custom automation builder "is available on Asana Starter, Advanced, Enterprise, and Enterprise+ tiers" and the pricing page lists "Unlimited automations" under Starter and not under the free Personal plan ([automations page](vendor-contract/asana/asana-automations-rules.txt), [pricing](vendor-contract/asana/asana-pricing-personal-starter.txt)); whether this Rule keeps running once the trial ends was not tested. Cursor Automations and Grok Bot were not used.

## The failure to ticket flow

`FailureTicketFlow.handle(report)` takes a `FailureReport` (pipeline, stage, run id and url, the log) and returns one of `created`, `commented`, `reopened`, `counted` or `deferred`.

- **Fingerprint.** The pipeline, the stage and the error lines of the log with timestamps, hashes, paths and numbers removed, hashed to 12 characters. A different error in the same stage is a different ticket; 100 noisy variants of each of four logs all kept their own fingerprint ([measured](test-runs/2026-12-01-regression-gate.txt)).
- **One ticket.** The fingerprint is written into the ticket (the Asana task name, an Azure DevOps tag), so the ticket is found again when the local ledger is lost, and an answer to a create that never arrived is not followed by a second create (the client raises `OutcomeUnknown`, the flow takes a 30 second lease and, once it has run out, looks for the tag before creating).
- **Comments are spaced** (`comment_gap`, 600 seconds by default) so a pipeline that fails every minute leaves one comment per gap and a running count, not a flood.
- **A closed ticket is reopened** with a comment when the same failure returns. In Asana the receiver learns of the closing from the webhook event; in Azure DevOps the flow reads the work item's state.
- **The log is redacted** (bearer tokens, `key=value` secrets, long token-like strings) and cut to 3,000 characters before it leaves the machine.

## The Asana webhook receiver

`AsanaWebhookReceiver` answers the handshake only for a hook id this process registered and only once (a different secret later is refused and audited), verifies `X-Hook-Signature` as an HMAC SHA256 over the raw body before reading it, claims each event once by the hash of its own JSON, answers 500 for an event whose handler failed so Asana resends it, and dead letters an event after five failed tries (answering 200 so Asana stops). Every decision is a row in an append only audit table: SQLite triggers refuse an UPDATE or DELETE, and each row carries the hash of the row before it, so `Ledger.verify_audit()` finds an edit, a removal or a reorder.

## The Azure DevOps pipeline

`devops/azure-pipelines.yml`: Test, a RegressionGate (`scripts/measure_orchestration.py` then `scripts/regression_gate.py` against `devops/baseline.json`), a GateAudit that reads the approval check configured on the `production-gate` Environment and fails the run when it has no approver, lets the requester approve their own run, or has no timeout (`scripts/audit_approval_gate.py`), a Deploy deployment job on that Environment (which therefore waits for its approval), and a ReportFailure stage with `condition: failed()` that reads the run's timeline and files one Boards work item per distinct failure (`scripts/ado_report_failure.py`). It is written for a self-hosted agent pool because a new organization has no Microsoft-hosted parallelism ([parallel jobs page](vendor-contract/azure-devops/ado-parallel-jobs.txt)).

## The spend anomaly throttle

`scripts/spend_throttle.py export.csv --monthly-cap 400000` reads an Azure Cost Management style export, flags a day at least `ratio` (2.0) times the median of the previous 7 days and above it by at least a floor, names the service it came from, and returns `allow` (exit 0), `cap` (10) with a daily cap, or `pause` (20) for an agent budget: the month to date at or past the cap, a day at 5 times its baseline, or a month that projects past the cap. On the generated export in the [run record](test-runs/2026-12-01-spend-throttle-generated-export.txt) a planted 7x run of one service on the last day is capped at 1.5 times the baseline and traced to that service; the same export without it is allowed. Money is integer cents, rounded half up; a file with two currencies is refused.

## Numbers

- **1,313 tests** in seven files, 83 seconds ([run](test-runs/2026-12-01-orchestration-pytest.txt)): the Asana client and the request loop (77, including 60 seeded worlds of outcomes), the webhook receiver (181, including 150 seeded worlds compared with a model written beside it), the Azure DevOps client and both gates (226, including 200 seeded worlds for the regression gate), the failure to ticket flow (223, including 120 simulated worlds of lost answers, wiped ledgers and people closing tickets), the spend detector (582, including 550 seeded worlds against a separate reference), the scripts (18) and the pipeline file (6).
- **97 deliberate breakages** of the code (`tests/mutation_check_orchestration.py`), each run in a copy and each required to turn red a test it names, all caught on Windows and again on the Linux CI runner ([output](test-runs/2026-12-01-orchestration-mutation.txt)). The first full pass left seven alive and caught 13 by a test other than the one named; the causes were tests that followed the code they guarded (the dead letter limit was imported from the module that defines it), a redaction test whose secret was cut away before it was checked, and equivalent changes. Each got the right test or was removed and listed in the harness's header. The first run on the Linux runner named an unexpected test for two guards because a fast machine reused the compiled copy of the previous breakage (same size, same second); the harness now deletes compiled copies before every run. Two kinds of change are not mutated because no test can see them: the constant time compare of the signature, and the key order of an event's canonical JSON.
- The real Asana run on 2026-12-01: handshake in 1.5 seconds, the webhook event for a completed task reached the receiver within 2 seconds of the API call, 10 audit rows, chain intact. The free tier's documented 150 requests per minute was not reached by 260 sequential requests, so a real 429 was never observed; that path is tested only against the stand-in.

## Not tested

- Azure DevOps was never used: not the client against the real REST API, not the `requesterCannotBeApprover` field name, not the build timeline call without a timeline id, not the HTML answer for a rejected token (the client's guess from reports, marked in the sources), not the pipeline on an agent, not an approval decision.
- No Azure subscription, Azure Monitor, Application Insights or Azure Cost Management export was used. The reader's column names come from Microsoft's saved page; whether a real export file has them in this form is unconfirmed.
- Asana approval tasks and the occurrence count custom field were not exercised against Asana (the count is written by the stand-in test only); the one Rule above is the only Rule, it reads and writes the Priority field, and it was not watched past the trial. A real 429 and a real Retry-After from Asana were not seen.
- The receiver ran behind a quick tunnel for one session. Nothing ran on a server, and nothing was left registered: the webhook was deleted at the end.
- The ledger is one SQLite file. Two machines sharing it, a very large audit table and file permissions on the stored webhook secret are not tested.
- No load test. The detector read 100,000 generated rows in about 0.6 to 1.0 seconds on this PC; that is the only speed figure.
- Cursor and Cursor Automations are not used here at all.
