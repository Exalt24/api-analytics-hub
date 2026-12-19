# MSP automation runbooks

One short runbook per function of the `MspAutomation` PowerShell module ([docs/msp.md](msp.md#the-powershell-module)): what it does, how to try it without changing anything, what to check afterwards, and how to put the change back. Written for a technician who has not read the code. Everything here was written from the vendors' public documentation and run only against stand-in servers on 127.0.0.1; none of it has run against a live NinjaOne, ConnectWise or Microsoft 365 tenant. The Windows executor has run on one Windows Server 2022 Evaluation machine, a domain controller in a virtual machine ([docs/windows-lab.md](windows-lab.md)), and has not run on a machine with a NinjaOne agent, so a first real run on a client belongs on a test machine.

## The habits that make a run safe

1. **Try it with `-WhatIf` first.** Every function that writes takes `-WhatIf` (nothing is written, the result says what would happen) and `-Confirm`. A dry run still reads: it asks the systems for facts, and writes nothing.
2. **Read the result, not the green text.** Each function returns objects. A lifecycle function returns an `Outcome` (`Complete`, `Incomplete`, `Failed`, `Refused`, `WhatIf`) and a list of `Facts`, each `Verified`, `Mismatch` or `Unreadable`. Only a `Verified` fact is done: the function re-reads the system after it writes and does not trust what the write answered.
3. **Keep a run log.** Give the remediation, patch, onboarding, offboarding, inventory and undo functions `-RunLog <file>`. One JSON line per decision is appended (time, run id, function, kind, target, action, result, reason, whether a ticket was opened) and nothing else: no password, token or request body is ever written. `Get-MspAutomationReport` reads it.
4. **Know the undo before you run.** The table below says how each write is put back and what cannot be.
5. **Tokens come from you.** `Connect-NinjaOne` and `Connect-ConnectWise` take the keys you hold, and `Connect-MspGraph` takes a token you got yourself (an app registration you manage). The module never signs in to Microsoft, never asks for a credential in a prompt and keeps tokens as SecureStrings out of every message.
6. **A throttled call waits.** A 429 waits the `Retry-After` the server sent (a wait over 60 seconds is returned as an error instead of slept), and a 5xx is tried again up to four times.

## What each write can be undone with

| Function | Undo | What cannot be undone |
|---|---|---|
| `Invoke-MspUserOnboarding` | `Undo-MspUserOnboarding -Result $r` (removes the groups and licences that run added, blocks sign in) or `-RollbackOnFailure` on the run | the user is blocked, not deleted; the manager stays (the saved Graph pages show how to assign one, not how to clear one) |
| `Invoke-MspUserOffboarding` | `Undo-MspUserOffboarding -Snapshot $r.Snapshot` (re-enables, restores direct licences and static groups) | revoked sign in sessions (users sign in again); dynamic group memberships, which Microsoft's rule decides; mailbox conversion was never done |
| `Invoke-MspPatchOrchestration` | `Undo-MspPatchMaintenance` cancels the maintenance window the run set | an installed patch: NinjaOne's saved API file has no uninstall route, so recovery is the client's own (restore, re-image) |
| `Set-NinjaDeviceMaintenance` | `Clear-NinjaDeviceMaintenance` (reads the device back) | |
| `Compare-MspInventory -Fix` | `Undo-MspInventoryFix` (old values back on an updated configuration, a created one deactivated) | nothing is ever deleted, so a created record stays, inactive |
| `New-ConnectWiseConfiguration` | `Update-ConnectWiseConfiguration -Active $false` | no delete is used |
| `Update-ConnectWiseConfiguration` | patch the old value back (the inventory run records it in `Before`) | |
| `Invoke-MspAlertRemediation` | none needed for the four actions it may run (clear temp files, restart an allowlisted service, reset DNS, resync time); a reboot is never run | deleted temp files; the ticket it opened (see the next row) |
| `New-ConnectWiseTicket`, `Add-ConnectWiseTicketNote` | none in the module: the saved ConnectWise pages show no delete or close call, so a technician closes the ticket and a note stays | |
| `Update-ConnectWiseTicket`, `Invoke-MspTicketTriage -Apply` | patch the old priority or board back with `Update-ConnectWiseTicket` (the ticket history has the old value) | the note `-Apply` added |
| `Invoke-MspWindowsAction` | none | deleted temp files stay deleted; a restarted service is a new process; the lab ran each action ([docs/windows-lab.md](windows-lab.md)) |

## Permissions, from the saved pages

NinjaOne: the app needs the `monitoring` scope to read and `management` to patch or schedule maintenance (the module refuses before sending when the session lacks it). Microsoft Graph, application permissions: `User.Create` (create), `User.ReadWrite.All` (update, manager), `User.EnableDisableAccount.All` with `User.Read.All` (block sign in), `LicenseAssignment.ReadWrite.All` and `LicenseAssignment.Read.All` (licences and subscriptions), `User.RevokeSessions.All` (revoke), `GroupMember.ReadWrite.All` (group add and remove), `Directory.Read.All` (a user's groups), `MailboxSettings.Read` (the mailbox check and the inbox rule audit), `MailboxSettings.ReadWrite` (switching an inbox rule). Policy baseline: `Policy.Read.All`, `DeviceManagementConfiguration.Read.All` (and `DeviceManagementEndpointSecurity.Read.All` for the policy list). ConnectWise: an API member allowed to read and write tickets and company configurations.

## Alerts

### `Invoke-MspAlertRemediation`
Reads NinjaOne's active alerts, decides from `data/remediation_rules.json`, runs an action through the executor you pass, re-reads the alert list up to three times and opens or raises a ConnectWise ticket only when the alert is still there or never had an action. **Dry run:** `-WhatIf` runs nothing and writes nothing. **Check after:** `Outcome` per alert (`Remediated`, `RemediationFailed`, `Ticketed`, `TicketRaised`, `Unchanged`); a `Remediated` alert is one that left NinjaOne's list. **Roll back:** nothing to undo; see the table.

### `Invoke-MspTicketTriage`
Gives a ticket a category, a priority, a route and the client's tier from `data/triage_rules.json`. Without `-Apply` it only reports. **Dry run:** leave `-Apply` off, or add `-WhatIf`. **Check after:** the ticket's priority and the note.

### `Invoke-MspWindowsAction`
Runs one of four allowlisted fixes on a Windows machine. The Linux tests cover its refusals and the way its arguments are built; its work ran on a Windows Server 2022 Evaluation machine in the lab ([docs/windows-lab.md](windows-lab.md)): restart-service (a running service, a stopped one, and through `-ComputerName`), clear-temp-files and reset-dns each with a reading before and after, and resync-time on a machine with no reachable time source, where it reports `Succeeded = false` and w32tm's own words. Its success branch for resync-time has not run. Try it on a test machine under the RMM before any client.

## Users

### `Invoke-MspUserOnboarding`
Creates the account, assigns the role's licences and groups from `data/onboarding_rules.json`, sets the manager and re-reads each fact. It refuses before writing (`unknown-role`, `bad-usage-location`, `already-exists`, `manager-not-found`, `unknown-sku:<part>`, `no-free-licence:<part>`). **Dry run:** `-WhatIf`. **Check after:** `Outcome` is `Complete` and every fact in `Facts` is `Verified`. A mailbox can appear late, so the report asks up to `verifyAttempts` times; the module cannot create or convert a mailbox (no saved Graph page says how). **Roll back:** `Undo-MspUserOnboarding -Result $r`, or run with `-RollbackOnFailure`.

### `Invoke-MspUserOffboarding`
Takes a snapshot, then blocks sign in, revokes sessions, removes the direct licences and the groups (a group in `keepGroups` is left alone; a dynamic group cannot be changed and makes the result `Incomplete`). A user in `protectedUsers` is refused. **Dry run:** `-WhatIf`. **Check after:** `Complete`, `Facts` all `Verified`, and read `NotDone` (mailbox conversion, the manager, kept and dynamic groups). Save the snapshot with `-SnapshotPath` before you trust a run. **Roll back:** `Undo-MspUserOffboarding -Snapshot $r.Snapshot`.

## Patching

### `Invoke-MspPatchOrchestration`
For each device: reads the pending patches, judges each against `data/patch_policy.json` (auto approve, hold for a person, blocked), and starts an apply only when everything NinjaOne has approved is something the policy allows, the client's tier is inside its maintenance window and no blackout covers the day. It sets a maintenance window, submits the apply, re-reads the pending list and the installation history, and cancels the window. A ticket is opened (or a note added to the device's open ticket) only when the patching failed. NinjaOne's saved API file has no route that approves a patch, so a patch the policy allows but NinjaOne has not approved is reported as `awaiting-approval`; approve it in NinjaOne. **Dry run:** `-WhatIf` reads and decides. **Check after:** `Outcome` is `Verified` and `MaintenanceCleared` is true. **Roll back:** `Undo-MspPatchMaintenance`; an installed patch cannot be undone from here.

### `Resolve-MspPatchDecision`, `Test-MspMaintenanceWindow`
Read only. The first shows what the policy would do with a patch list, the second whether an instant is inside a tier's window (a blackout wins) and when the next window opens. Use them to check an edit of the policy file.

### `Get-NinjaDevice`, `Get-NinjaDevicePatch`, `Set-NinjaDeviceMaintenance`, `Clear-NinjaDeviceMaintenance`
The calls the orchestration is built from. The two writes need the `management` scope and take `-WhatIf`.

## Incidents

### `Invoke-MspRansomwareTriage`
Read only. Walks a folder (a share, a profile, a test tree) and reports what it can prove: files whose content no longer matches their extension and whose first bytes have an entropy of at least 7.2 bits per byte (`EncryptedContent`), a known extension followed by an unknown one (`DoubleExtension`), a ransom note found by name and confirmed by its words, the busiest ten minutes of flagged writes (`Burst`), and the earliest flagged write (`RestorePoint`, restore from the newest backup taken before it). `Verdict` is `Likely` (five or more encrypted files, or one and a note), `Possible` or `None`; `NextSteps` lists the five containment steps in order (isolate, stop the spread, scope, protect the backups and name the restore point, escalate and record). A real `.docx`, `.zip`, `.pdf` or `.png` is high entropy too and starts with its signature, so it is not flagged; a file under 512 bytes is counted as `TooSmall` and never judged. **Dry run:** nothing to roll back, it writes nothing. **Check after:** compare `Flagged` against a listing of the share by hand before acting on `Likely`. Not run against real ransomware or a real share, only against files the tests write.

### `Get-MspInboxRuleFinding`
Read only. Reads a mailbox's inbox rules from `GET /users/{id}/mailFolders/inbox/messageRules`, resolves a move to a folder id into the folder's name, and rates each rule `High` (forward, forward as attachment or redirect to an address outside `-InternalDomain`; permanent delete; delete with no conditions or with security or payment words; move to a hidden folder such as RSS Subscriptions, Archive or Conversation History), `Medium` (mark as read or sensitive words without a hiding action) or `Low`. `Verdict` is `Suspicious` when any rule is `High`, `Review` when any is `Medium`, otherwise `Clear`. **Check after:** read the rule's `Reasons`, then ask the user.

### `Set-MspInboxRuleEnabled`
Switches one rule off (or back on) with `PATCH /users/{id}/mailFolders/inbox/messageRules/{rule}` and `isEnabled`, then reads the rule again; `Complete` only when the fresh read shows the wanted state. A rule already in that state is `NoChange` and nothing is written. **Dry run:** `-WhatIf`. **Roll back:** the same call with `-Enabled $true`. It disables, it never deletes a rule, so the rule and its `Reasons` stay as evidence. The Graph side is a stand-in written from the saved pages ([docs/vendor-contract/graph-mailbox-rules](vendor-contract/graph-mailbox-rules)), never a live mailbox. Pair it with the offboarding runbook's `revokeSignInSessions` step when an account is compromised.

## Inventory

### `Compare-MspInventory`
Lists, per client, the devices NinjaOne has and ConnectWise lacks (`Missing`), the configurations with no device (`Extra`), a second record for one device (`Duplicate`), the fields that differ (`Mismatch`), and with `-IncludeSoftware` the baseline software that is missing or forbidden. The two records are matched on the NinjaOne uid kept in the configuration's `deviceIdentifier`. **Dry run:** without `-Fix` it only reports; `-Fix -WhatIf` shows what it would create and patch. **Check after:** `FixVerified` is true on every fixed row. **Roll back:** `Undo-MspInventoryFix`.

### `Get-ConnectWiseConfiguration`, `New-ConnectWiseConfiguration`, `Update-ConnectWiseConfiguration`
The calls the comparison is built from; the two writes take `-WhatIf`.

## Reports

### `Get-MspAutomationReport`
Reads the run log and prints the success rate, alerts auto-resolved against ticketed (the ticket reduction), the failed attempts with their reasons, an estimate of technician minutes saved and whether the targets in `data/slo.json` are met. **The minutes are an assumption** (`data/time_saved.json` holds a person's guess of how long each action takes by hand), never a measurement; change them to the desk's own timing before quoting the figure. A target is judged only with enough data (`NoData` otherwise). `-PrometheusPath` writes the counts in the Prometheus text format.

## Connecting

`Connect-NinjaOne` (OAuth client credentials), `Connect-ConnectWise` (company, public and private key, client id) and `Connect-MspGraph` (a token you hold; the host must be `graph.microsoft.com` or one you name with `-AllowedHost`) build the sessions; `Get-NinjaAlert`, `Get-ConnectWiseTicket` and `Get-MspGraphUser` read.

## Deployment pattern

Keep the module and its `data/*.json` files in one folder under version control; a change to a rules file changes both the module and the Python oracle that the tests compare it with, so run `pwsh msp-powershell/tests/Invoke-Tests.ps1` after an edit (a malformed file is refused when it loads). Run scheduled work (the remediation runbook, the patch run, the inventory comparison) from a machine you control with `-RunLog` set to a folder the report reads, start every new schedule with `-WhatIf` for a cycle, and review the report weekly. The CI job runs on Linux only: the executor's work runs in the local Windows lab ([docs/windows-lab.md](windows-lab.md)), and a machine under a NinjaOne agent is the one thing not yet used.
