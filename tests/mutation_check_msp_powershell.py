# LIFESPAN: permanent (the repo's own mutation check for the MspAutomation PowerShell module, run by hand and in CI)
"""Mutation control for msp-powershell/: break each guard of the PowerShell module one at a time and prove the Pester tests notice.

It follows tests/mutation_check_msp.py. Each mutant names the test that must be among the failures, so a guard cannot be "covered" by an unrelated test that happens to break.
Only the Pester files that guard a target run for it. Needs PowerShell 7 (`pwsh`) with Pester 5 and python on the path; the stand-in servers are started by the tests themselves.

THIS EDITS THE SOURCE FILES IN PLACE. It writes each mutation into the real file, runs the tests, and writes the original bytes back. Run it in a COPY of the repository, never in a tree
a sync might commit: a killed process can leave a weakened guard in the source, and `git diff` is how to check. A normal exit, Ctrl-C and SIGTERM all restore the files first.

A mutant marked LINUX_ONLY is guarded by a test that is skipped on Windows (the platform check of the real executor). On Windows it is reported as skipped, not as killed; the Linux CI job runs it.

    python tests/mutation_check_msp_powershell.py --check-targets      only confirm every guard finds its text exactly once
    python tests/mutation_check_msp_powershell.py --only triage        one target (common, ninjaone, connectwise, remediation, triage, windows, rules, and the targets of the Graph, patch, inventory and report code)
    python tests/mutation_check_msp_powershell.py --match offline,tie  only the guards whose name holds a word
    python tests/mutation_check_msp_powershell.py                      every guard
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOD = ROOT / "msp-powershell" / "MspAutomation"
TESTS = "msp-powershell/tests/"
BASELINE_TIMEOUT_SECONDS = 600
MUTANT_TIMEOUT_SECONDS = 400
LINUX_ONLY = "LINUX_ONLY"

#: name -> (source file, the Pester files that guard it)
TARGETS = {
    "common": (MOD / "Private" / "Common.ps1", [TESTS + "Clients.Tests.ps1", TESTS + "Triage.Tests.ps1"]),
    "ninjaone": (MOD / "Private" / "NinjaOne.ps1", [TESTS + "Clients.Tests.ps1"]),
    "ninja_session": (MOD / "Public" / "Connect-NinjaOne.ps1", [TESTS + "Clients.Tests.ps1"]),
    "ninja_alert": (MOD / "Public" / "Get-NinjaAlert.ps1", [TESTS + "Clients.Tests.ps1"]),
    "connectwise": (MOD / "Private" / "ConnectWise.ps1", [TESTS + "Clients.Tests.ps1"]),
    "cw_connect": (MOD / "Public" / "Connect-ConnectWise.ps1", [TESTS + "Clients.Tests.ps1"]),
    "cw_tickets": (MOD / "Public" / "Get-ConnectWiseTicket.ps1", [TESTS + "Clients.Tests.ps1"]),
    "cw_new": (MOD / "Public" / "New-ConnectWiseTicket.ps1", [TESTS + "Clients.Tests.ps1"]),
    "cw_update": (MOD / "Public" / "Update-ConnectWiseTicket.ps1", [TESTS + "Clients.Tests.ps1"]),
    "cw_note": (MOD / "Public" / "Add-ConnectWiseTicketNote.ps1", [TESTS + "Clients.Tests.ps1"]),
    "resolve": (MOD / "Public" / "Resolve-MspRemediationAction.ps1", [TESTS + "Remediation.Tests.ps1"]),
    "remediation": (MOD / "Public" / "Invoke-MspAlertRemediation.ps1", [TESTS + "Remediation.Tests.ps1"]),
    "triage": (MOD / "Public" / "Invoke-MspTicketTriage.ps1", [TESTS + "Triage.Tests.ps1"]),
    "windows": (MOD / "Public" / "Invoke-MspWindowsAction.ps1", [TESTS + "WindowsAction.Tests.ps1"]),
    "remediation_rules": (MOD / "data" / "remediation_rules.json", [TESTS + "Remediation.Tests.ps1"]),
    "triage_rules": (MOD / "data" / "triage_rules.json", [TESTS + "Triage.Tests.ps1"]),
}

TESTS_ALL_RULES = [TESTS + "Lifecycle.Tests.ps1", TESTS + "Patch.Tests.ps1", TESTS + "Inventory.Tests.ps1", TESTS + "Observability.Tests.ps1"]
TARGETS.update({
    "graph_private": (MOD / "Private" / "Graph.ps1", [TESTS + "Graph.Tests.ps1", TESTS + "Lifecycle.Tests.ps1"]),
    "lifecycle_private": (MOD / "Private" / "Lifecycle.ps1", [TESTS + "Lifecycle.Tests.ps1"]),
    "datafiles": (MOD / "Private" / "DataFiles.ps1", TESTS_ALL_RULES),
    "runlog": (MOD / "Private" / "RunLog.ps1", [TESTS + "Observability.Tests.ps1"]),
    "patch_private": (MOD / "Private" / "Patch.ps1", [TESTS + "Patch.Tests.ps1"]),
    "inventory_private": (MOD / "Private" / "Inventory.ps1", [TESTS + "Inventory.Tests.ps1"]),
    "graph_connect": (MOD / "Public" / "Connect-MspGraph.ps1", [TESTS + "Graph.Tests.ps1"]),
    "graph_user": (MOD / "Public" / "Get-MspGraphUser.ps1", [TESTS + "Graph.Tests.ps1"]),
    "onboarding": (MOD / "Public" / "Invoke-MspUserOnboarding.ps1", [TESTS + "Lifecycle.Tests.ps1"]),
    "offboarding": (MOD / "Public" / "Invoke-MspUserOffboarding.ps1", [TESTS + "Lifecycle.Tests.ps1"]),
    "undo_onboarding": (MOD / "Public" / "Undo-MspUserOnboarding.ps1", [TESTS + "Lifecycle.Tests.ps1"]),
    "undo_offboarding": (MOD / "Public" / "Undo-MspUserOffboarding.ps1", [TESTS + "Lifecycle.Tests.ps1"]),
    "ninja_device": (MOD / "Public" / "Get-NinjaDevice.ps1", [TESTS + "Patch.Tests.ps1"]),
    "ninja_patch": (MOD / "Public" / "Get-NinjaDevicePatch.ps1", [TESTS + "Patch.Tests.ps1"]),
    "ninja_maintenance_set": (MOD / "Public" / "Set-NinjaDeviceMaintenance.ps1", [TESTS + "Patch.Tests.ps1"]),
    "ninja_maintenance_clear": (MOD / "Public" / "Clear-NinjaDeviceMaintenance.ps1", [TESTS + "Patch.Tests.ps1"]),
    "window": (MOD / "Public" / "Test-MspMaintenanceWindow.ps1", [TESTS + "Patch.Tests.ps1"]),
    "decision": (MOD / "Public" / "Resolve-MspPatchDecision.ps1", [TESTS + "Patch.Tests.ps1"]),
    "patching": (MOD / "Public" / "Invoke-MspPatchOrchestration.ps1", [TESTS + "Patch.Tests.ps1"]),
    "undo_patch": (MOD / "Public" / "Undo-MspPatchMaintenance.ps1", [TESTS + "Patch.Tests.ps1"]),
    "cw_config_get": (MOD / "Public" / "Get-ConnectWiseConfiguration.ps1", [TESTS + "Inventory.Tests.ps1"]),
    "cw_config_new": (MOD / "Public" / "New-ConnectWiseConfiguration.ps1", [TESTS + "Inventory.Tests.ps1"]),
    "cw_config_update": (MOD / "Public" / "Update-ConnectWiseConfiguration.ps1", [TESTS + "Inventory.Tests.ps1"]),
    "inventory": (MOD / "Public" / "Compare-MspInventory.ps1", [TESTS + "Inventory.Tests.ps1"]),
    "undo_inventory": (MOD / "Public" / "Undo-MspInventoryFix.ps1", [TESTS + "Inventory.Tests.ps1"]),
    "report": (MOD / "Public" / "Get-MspAutomationReport.ps1", [TESTS + "Observability.Tests.ps1"]),
    "rules_onboarding": (MOD / "data" / "onboarding_rules.json", [TESTS + "Lifecycle.Tests.ps1"]),
    "rules_patch": (MOD / "data" / "patch_policy.json", [TESTS + "Patch.Tests.ps1"]),
    "rules_inventory": (MOD / "data" / "inventory_mapping.json", [TESTS + "Inventory.Tests.ps1"]),
    "rules_slo": (MOD / "data" / "slo.json", [TESTS + "Observability.Tests.ps1"]),
    "rules_minutes": (MOD / "data" / "time_saved.json", [TESTS + "Observability.Tests.ps1"]),
})
TARGETS["ninjaone"] = (MOD / "Private" / "NinjaOne.ps1", [TESTS + "Clients.Tests.ps1", TESTS + "Patch.Tests.ps1"])

# (target, name, [(old, new), ...], test-name fragments of which at least one must be among the failures, why, flags)
MUTATIONS: list[tuple] = []


def mutations(target: str, rows: list[tuple]) -> None:
    for row in rows:
        name, edits, expected, why = row[:4]
        MUTATIONS.append((target, name, edits, expected, why, row[4] if len(row) > 4 else "", row[5] if len(row) > 5 else None))


# ---------------------------------------------------------------------- shared helpers
mutations("common", [
    ("http to a real host allowed", [("if ($Url.Scheme -ne 'https' -and -not ($loopback -and $Url.Scheme -eq 'http')) {", "if ($false) {")],
     ["http to a real host"], "a key must never travel over plain http to a real host"),
    ("user name and query allowed in an address", [("if ($Url.UserInfo -or $Url.Query -or $Url.Fragment) {", "if ($false) {")],
     ["a user name in the address", "a query string", "a fragment"], "an address with a user name or query can carry a credential somewhere else"),
    ("path allowed where none belongs", [("if (-not $AllowPath -and $path) {", "if ($false) {")],
     ["a path where none is allowed"], "the NinjaOne address is a bare host"),
    ("429 not retried", [("$retryable = 429, 500, 502, 503, 504", "$retryable = 500, 502, 503, 504")],
     ["waits what Retry-After says"], "a throttled call must wait and try again"),
    ("own delay does not double", [("return $BaseDelaySeconds * [math]::Pow(2, $Attempt - 1)", "return $BaseDelaySeconds")],
     ["doubles its own delay"], "the back off must grow"),
    ("Retry-After cap not applied", [("if ($wait -gt $MaxWaitSeconds) {", "if ($false) {")],
     ["longer than the cap"], "a script must not sleep for an hour"),
    ("retries never stop", [("if ($attempt -ge $MaxAttempts) { throw", "if ($attempt -ge 1000) { throw")],
     ["gives up after four attempts"], "a retry loop needs a bound"),
    ("retry after date not read", [("if ([datetimeoffset]::TryParse($RetryAfter.Trim(), [cultureinfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::AssumeUniversal, [ref]$date)) {", "if ($false) {")],
     ["HTTP date"], "Retry-After may be a date"),
    ("remediation action name not checked", [("if ($rule.action -notin $known) {", "if ($false) {")],
     ["an action the module does not have"], "a typo in the rules table must fail at load"),
    ("duplicate rule id not checked", [("if (@($ids | Select-Object -Unique).Count -ne $ids.Count) {", "if ($false) {")],
     ["a rule id twice"], "two rules with one id hide each other"),
    ("risk word not checked", [("if ($rule.risk -notin 'low', 'high') {", "if ($false) {")],
     ["neither low nor high"], "a risk other than low or high would be read as safe"),
    ("severity level not checked", [("if ([int]$severity.Value -lt 1 -or [int]$severity.Value -gt $levels.Count) {", "if ($false) {")],
     ["severity mapped to a level that does not exist"], "a severity must map to a real priority"),
    ("priority level order not checked", [("if ([int]$levels[$i].level -ne $i + 1) {", "if ($false) {")],
     ["priority levels out of order"], "the level numbers are how urgency is compared"),
    ("several word keyword matched as a substring", [("return (' ' + $haystack + ' ').Contains(' ' + ($needle -join ' ') + ' ')", "return $haystack.Contains($needle -join ' ')")],
     ["does not match a keyword inside a longer word", "oracle"], "vpn must not match vpns"),
])

# ---------------------------------------------------------------------- NinjaOne
mutations("ninjaone", [
    ("sign in asks for the wrong grant", [("grant_type    = 'client_credentials'", "grant_type    = 'password'")],
     ["signs in once"], "NinjaOne's flow is client credentials"),
    ("token kept as plain text", [("$Session.Token = ConvertTo-SecureString -String $accessToken -AsPlainText -Force", "$Session.Token = $accessToken")],
     ["signs in once", "keeps the token out"], "the token must not print"),
    ("401 does not renew the token", [("if ($response.StatusCode -eq 401 -and $try -eq 1) {", "if ($false) {")],
     ["renews the token once when the server has forgotten it"], "a revoked token must be replaced once"),
    ("expiry not checked before a call", [("if ([datetimeoffset]::UtcNow -ge $Session.ExpiresAt) { Sync-NinjaOneToken -Session $Session }", "")],
     ["renews a token that is about to expire"], "an expired token fails the call"),
    ("refused sign in not reported", [("if ($response.StatusCode -ne 200) {\n        $word = 'no error word'", "if ($false) {\n        $word = 'no error word'")],
     ["refuses a wrong secret", "refuses a scope"], "a refused app registration must stop the run"),
])
mutations("ninja_session", [
    ("default scope widened", [("[ValidatePattern('^[A-Za-z_]+( [A-Za-z_]+)*$')][string]$Scope = 'monitoring'", "[ValidatePattern('^[A-Za-z_]+( [A-Za-z_]+)*$')][string]$Scope = 'monitoring management'")],
     ["asks only for the monitoring scope", "refuses a scope"], "the module must be read-only by default"),
])
mutations("ninja_alert", [
    ("device filter dropped", [("if ($PSBoundParameters.ContainsKey('DeviceId') -and [int](Get-MspProperty -InputObject $alert -Name 'deviceId' -Default -1) -ne $DeviceId) { continue }", "")],
     ["narrows by device"], "-DeviceId must narrow"),
    ("uid filter dropped", [("if ($Uid -and [string](Get-MspProperty -InputObject $alert -Name 'uid' -Default '') -ne $Uid) { continue }", "")],
     ["narrows by device"], "verification reads one alert by uid"),
    ("source type filter dropped", [("if ($SourceType -and [string](Get-MspProperty -InputObject $alert -Name 'sourceType' -Default '') -ne $SourceType) { continue }", "")],
     ["narrows by device"], "-SourceType must narrow even when the server ignores the filter"),
])

# ---------------------------------------------------------------------- ConnectWise
mutations("connectwise", [
    ("next page on another host followed", [("if ($next.Scheme -ne $api.Scheme -or $next.Authority -ne $api.Authority -or $next.AbsolutePath.Contains('..') -or", "if ($next.AbsolutePath.Contains('..') -or")],
     ["next page on another host"], "the keys must never be sent to a host the answer names"),
    ("next page path not checked", [("-or -not $next.AbsolutePath.StartsWith($api.AbsolutePath.TrimEnd('/') + '/', [System.StringComparison]::Ordinal)) {", ") {")],
     ["under another path"], "the keys must only go to the API path"),
    ("clientId header dropped", [("clientId = $Session.ClientId;", "x = $Session.ClientId;")],
     ["wrong clientId", "sends Basic company"], "the OpenAPI file marks clientId required"),
    ("forward-only header never sent", [("if ($ForwardOnly) { $headers['pagination-type'] = 'forward-only' }", "")],
     ["forward-only paging on every page"], "paging by page number skips records that change while it runs"),
    ("body not sent as JSON", [("$params.ContentType = 'application/json'", "$params.ContentType = 'text/plain'")],
     ["creates a ticket with a priority"], "the API reads JSON"),
])
mutations("cw_connect", [
    ("company dropped from the Basic string", [("$raw = '{0}+{1}:{2}' -f $CompanyId,", "$raw = '{1}:{2}' -f $CompanyId,")],
     ["sends Basic company+public:private"], "the company id is part of how ConnectWise reads the keys"),
    ("keys not verified at sign in", [("if ($response.StatusCode -ne 200) { throw \"ConnectWise refused", "if ($false) { throw \"ConnectWise refused")],
     ["refuses a wrong private key", "wrong clientId"], "a wrong key must be found before a ticket is touched"),
    ("verify call made with -SkipVerify", [("if (-not $SkipVerify) {", "if ($true) {")],
     ["makes no call with -SkipVerify"], "-SkipVerify means no call"),
])
mutations("cw_tickets", [
    ("duplicate ticket id allowed", [("if (-not $seenIds.Add([int]$rowId)) { throw \"ConnectWise returned ticket $rowId twice.\" }", "")],
     ["stops a cursor that loops"], "a cursor that loops back would double every ticket"),
    ("open filter dropped", [("if ($OpenOnly -and [bool](Get-MspProperty -InputObject $row -Name 'closedFlag' -Default $false)) { continue }", "")],
     ["keeps only open tickets"], "-OpenOnly must drop closed tickets"),
    ("404 on a ticket id thrown", [("if ($response.StatusCode -eq 404) { return }", "")],
     ["does not retry a 404"], "a missing ticket is nothing, not an error"),
    ("list shape not checked", [("if ($rows -isnot [array]) { throw 'ConnectWise answered the ticket list with something that is not a list.' }", "")],
     ["answer that is not a list"], "an object where a list belongs is a changed answer"),
])
mutations("cw_new", [
    ("summary length not limited", [("[ValidateLength(1, 100)]", "[ValidateLength(1, 1000)]")],
     ["refuses a summary over 100"], "the OpenAPI file caps summary at 100 characters"),
    ("blank summary allowed", [("if ([string]::IsNullOrWhiteSpace($Summary)) { throw", "if ($false) { throw")],
     ["refuses a summary over 100"], "a blank ticket is not a ticket"),
    ("-WhatIf ignored on create", [("if (-not $PSCmdlet.ShouldProcess(\"ConnectWise company $CompanyId\", \"create ticket '$($Summary.Trim())'\")) { return }", "")],
     ["writes nothing under -WhatIf"], "-WhatIf must not write"),
    ("create status not checked", [("if ($response.StatusCode -ne 201) { throw", "if ($false) { throw")],
     ["refuses a priority this tenant does not have"], "a 400 must not be read as a created ticket"),
])
mutations("cw_update", [
    ("empty patch sent", [("if ($operations.Count -eq 0) { throw", "if ($false) { throw")],
     ["refuses an empty patch"], "an empty patch changes nothing and hides a mistake"),
    ("-WhatIf ignored on patch", [("if (-not $PSCmdlet.ShouldProcess(\"ConnectWise ticket $Id\", 'patch ' + (($operations | ForEach-Object { $_.path }) -join ', '))) { return }", "")],
     ["writes nothing under -WhatIf"], "-WhatIf must not write"),
    ("patch status not checked", [("if ($response.StatusCode -ne 200) { throw", "if ($false) { throw")],
     ["patches the priority and refuses an empty patch"], "a 404 must not be read as a patched ticket"),
])
mutations("cw_note", [
    ("blank note allowed", [("if ([string]::IsNullOrWhiteSpace($Text)) { throw", "if ($false) { throw")],
     ["adds a note and refuses a blank one"], "a blank note is noise"),
    ("-WhatIf ignored on note", [("if (-not $PSCmdlet.ShouldProcess(\"ConnectWise ticket $TicketId\", 'add a note')) { return }", "")],
     ["writes nothing under -WhatIf"], "-WhatIf must not write"),
])

# ---------------------------------------------------------------------- remediation decision and runbook
mutations("resolve", [
    ("later rule overrides the first", [("            $matched = $rule\n            break\n", "            $matched = $rule\n")],
     ["lets the first matching rule decide"], "the first matching rule decides"),
    ("text phrases ignored", [("if ($phrases.Count -gt 0 -and -not ($phrases | Where-Object { Test-MspPhrase -TextWords $text -Phrase $_ })) { continue }", "")],
     ["script result that is not about time"], "a script result is about time only when its text says so"),
    ("high risk rule runs", [("if ($matched.risk -ne 'low') { & $refuse 'high-risk'; return }", "")],
     ["reboot request"], "a reboot is never automatic"),
    ("offline device runs", [("if ([bool](Get-MspProperty -InputObject $device -Name 'offline' -Default $false)) { & $refuse 'device-offline'; return }", "")],
     ["device that is offline"], "nothing can run on an offline device"),
    ("node class not checked", [("if (-not $nodeClass -or $nodeClass -notin @($matched.nodeClasses)) { & $refuse 'node-class'; return }", "")],
     ["Linux server", "no node class"], "a Windows action must not go to a Linux server"),
    ("service allowlist not enforced", [("if (-not $named -or -not $service) { & $refuse 'service-not-allowlisted'; return }", "")],
     ["service not on the allowlist", "names no service", "empty quotes"], "only allowlisted services may be restarted"),
    ("service match case sensitive", [("Where-Object { $_ -ieq $named }", "Where-Object { $_ -ceq $named }")],
     ["allowlist spelling"], "service names are not case sensitive"),
])
mutations("remediation", [
    ("an open ticket does not stop a second attempt", [("if ($runIt -and $existing) { $runIt = $false; $reason = 'already-ticketed' }", "")],
     ["one automatic attempt per alert"], "each scheduled run must not retry a fix that already failed"),
    ("action budget not enforced", [("if ($runIt -and $ran -ge $budget) { $runIt = $false; $reason = 'action-budget' }", "")],
     ["stops running actions after the budget"], "a bad rule must not touch every machine"),
    ("executor result trusted over the alert list", [("if (@(Get-NinjaAlert -Session $NinjaSession -Uid $uid).Count -eq 0) { $verified = $true; break }", "$verified = $true; break")],
     ["still there after three checks"], "a fix is verified by the alert clearing, not by what the executor says"),
    ("failed attempt does not raise the priority", [("-AttemptFailed:$failed", "-AttemptFailed:$false")],
     ["still there after three checks"], "a failed fix is more urgent than an alert nobody touched"),
    ("equal priority raises a ticket again", [("if ($level -lt $current) {", "if ($level -le $current) {")],
     ["one automatic attempt per alert"], "a scheduled run must not add a note each time"),
    ("closed tickets count as open", [("Get-ConnectWiseTicket -Session $ConnectWiseSession -OpenOnly", "Get-ConnectWiseTicket -Session $ConnectWiseSession")],
     ["ignores a CLOSED ticket"], "a closed ticket is not an open one"),
    ("an executor that throws stops the run", [("$detail = 'the executor threw: ' + $_.Exception.GetType().Name", "throw")],
     ["executor that throws"], "one failed fix must not stop the other alerts"),
    ("-WhatIf still runs the action", [("if ($PSCmdlet.ShouldProcess(\"alert $marker on $deviceName\", \"run $($decision.Action)\")) {", "if ($true) {")],
     ["under -WhatIf runs nothing"], "-WhatIf must run nothing"),
    ("long ticket summary not cut", [("if ($summary.Length -gt 100) {", "if ($false) {")],
     ["cuts a long ticket summary"], "ConnectWise caps a summary at 100 characters"),
    ("company mapping ignored", [("Get-MspProperty -InputObject $rules.companies -Name $org -Default $rules.defaultCompany", "Get-MspProperty -InputObject $rules.companies -Name 'none' -Default $rules.defaultCompany")],
     ["files the ticket under the company"], "a ticket belongs to the client the device belongs to"),
    ("a fixed alert still gets a ticket", [("if ($outcome -ne 'Remediated' -and $outcome -ne 'WhatIf') {", "if ($outcome -ne 'WhatIf') {")],
     ["fixes an alert, checks it, and opens no ticket"], "a fixed alert is the ticket that was not needed"),
])
mutations("remediation_rules", [
    ("reboot rule marked low risk", [('"risk": "high",', '"risk": "low",')],
     ["reboot request"], "the reboot rule must stay high risk"),
    ("disk rule allowed on Linux", [('"nodeClasses": ["WINDOWS_SERVER", "WINDOWS_WORKSTATION"]\n    },\n    {\n      "id": "service-stopped"', '"nodeClasses": ["WINDOWS_SERVER", "WINDOWS_WORKSTATION", "LINUX_SERVER"]\n    },\n    {\n      "id": "service-stopped"')],
     ["Linux server"], "the disk action is a Windows action"),
])

# ---------------------------------------------------------------------- triage
mutations("triage", [
    ("a tie goes to the later category", [("if ($hits.Count -gt $bestHits.Count) {", "if ($hits.Count -ge $bestHits.Count -and $hits.Count -gt 0) {")],
     ["tie between Security and Email", "oracle"], "a tie must go to the category listed first"),
    ("no keyword not marked for a person", [("$needsHuman = $null -eq $best", "$needsHuman = $false")],
     ["fallback category"], "a ticket nothing matched needs a person"),
    ("category minimum level ignored", [("if ($null -ne $minLevel) { $level = [math]::Min($level, [int]$minLevel) }", "")],
     ["never less urgent than its minimum"], "a security ticket is never low priority"),
    ("priority not held at the lowest level", [("$level = [math]::Min([math]::Max($level, 1), $lowest)", "$level = [math]::Max($level, 1)")],
     ["held at the lowest level"], "there is no priority 5"),
    ("urgent steps not capped", [("[math]::Min($urgent.Count * [int]$rules.urgentStep, [int]$rules.urgentMaxSteps)", "($urgent.Count * [int]$rules.urgentStep)")],
     ["oracle"], "three urgent words must not outrank a real outage"),
    ("client name spacing not normalised", [(r"$key = (($companyName -split '\s+' | Where-Object { $_ }) -join ' ').ToLowerInvariant()", "$key = $companyName.ToLowerInvariant()")],
     ["ignoring case and spacing", "oracle"], "two spaces in a name are one"),
    ("priority desk never used", [("if ($tier -in @($rules.priorityDeskTiers) -and $level -le [int]$rules.priorityDeskMaxLevel) {", "if ($false) {")],
     ["priority desk"], "an urgent ticket for the top tier goes to the priority desk"),
    ("device names matched inside longer words", [("'(?<![A-Za-z0-9-])[A-Za-z]{2,4}-[0-9]{2,4}(?![A-Za-z0-9-])'", "'[A-Za-z]{2,4}-[0-9]{2,4}'")],
     ["device names that stand alone", "oracle"], "ABCDE-123 is not a device"),
    ("-Apply without a session not refused", [("if ($Apply -and -not $Session) { throw", "if ($false) { throw")],
     ["refuses -Apply with no session"], "-Apply needs somewhere to write"),
    ("writes without -Apply", [("        if ($Apply) {\n            if ($null -eq $ticketId)", "        if ($true) {\n            if ($null -eq $ticketId)")],
     ["writes nothing without -Apply"], "triage only reads unless -Apply"),
])
mutations("triage_rules", [
    ("Security loses its minimum level", [('"minLevel": 2,', '"minLevel": 4,')],
     ["never less urgent than its minimum"], "a security ticket is never low priority"),
    ("platinum clients lose their shift", [('"platinum": -1,', '"platinum": 0,')],
     ["urgent network outage for a platinum client", "ignoring case and spacing"], "the top tier is the more urgent"),
])

# ---------------------------------------------------------------------- the real executor's refusals
mutations("windows", [
    ("service allowlist not enforced", [("if (-not $Service -or -not $listed) { throw", "if ($false) { throw")],
     ["service that is not on the allowlist", "no service"], "only allowlisted services may be restarted"),
    ("a service accepted on an action that takes none", [("elseif ($Service) {", "elseif ($false) {")],
     ["takes none"], "a stray service name must not be ignored"),
    ("platform check removed", [("if (-not $IsWindows) { throw", "if ($false) { throw")],
     ["not Windows"], "Windows work must not start elsewhere", LINUX_ONLY),
])


# ====================================================================== the Graph client, the lifecycle, patching, inventory and the report (added with the second module version)
mutations("graph_private", [
    ("a next link on another host followed", [("$next.Authority -ne $origin.Authority", "$false")], ["next link only on its own host"], "the token must never be sent to a host the answer names"),
    ("a next link on another scheme followed", [("$next.Scheme -ne $origin.Scheme", "$false")], ["next link only on its own host"], "an https API must not be read over http through a link"),
    ("a next link outside /v1.0/ followed", [("-not $next.AbsolutePath.StartsWith('/v1.0/', [System.StringComparison]::Ordinal)", "$false")], ["next link only on its own host"], "the token must only go to the API"),
    ("a next link given twice followed", [("if (-not $seenUrls.Add($url)) {", "if ($false) {")], ["given twice even when every page holds new users"], "a link that names itself would loop"),
    ("a user seen twice accepted", [("if (-not $seenIds.Add($id)) {", "if ($false) {")], ["loops back"], "the same user twice doubles a fact"),
    ("the page bound is far too high", [("for ($page = 1; $page -le 1000; $page++) {", "for ($page = 1; $page -le 10000; $page++) {")], ["stops after 1000 pages"], "a cursor that never ends needs a bound"),
    ("an answer that is not a list accepted", [("if ($null -eq $valueProperty -or $valueProperty.Value -isnot [array]) {", "if ($false) {")], ["not a list"], "an object where a list belongs is a changed answer"),
    ("a next link that is not an address followed", [("if ($link -isnot [string] -or -not [uri]::TryCreate($link, [System.UriKind]::Absolute, [ref]$next)) {", "if ($false) {")], ["not an address"], "a link that is not an address is not followed"),
    ("accountEnabled not selected", [("$select = 'accountEnabled,usageLocation,", "$select = 'usageLocation,")], ["creates the user", "select"], "Graph does not return accountEnabled without $select"),
    ("a missing user not recognised", [("if ($response.StatusCode -eq 404) { return [pscustomobject]@{ PSTypeName = 'MspAutomation.GraphUserState'", "if ($response.StatusCode -eq 999) { return [pscustomobject]@{ PSTypeName = 'MspAutomation.GraphUserState'")],
     ["does not exist", "refuses a user that does not exist"], "a missing user is not an error"),
    ("every licence read as direct", [("Where-Object { $null -eq (Get-MspProperty -InputObject $_ -Name 'assignedByGroup' -Default $null) }", "Where-Object { $true }")], ["inherited licence"], "a group licence cannot be removed from the user"),
    ("a dynamic group not recognised", [("-contains 'DynamicMembership'", "-contains 'NotARealGroupType'")], ["dynamic group alone"], "a dynamic group cannot lose a member"),
    ("a mailbox that cannot be read counted as readable", [("$mailboxReadable = ($box.StatusCode -eq 200)", "$mailboxReadable = $true")], ["mailbox when it appears late"], "an unreadable mailbox is not a mailbox"),
    ("the request is sent without the bearer word", [('Authorization = "Bearer $bearer"', 'Authorization = "$bearer"')], ["default properties", "creates the user"], "Graph reads Bearer"),
])
mutations("lifecycle_private", [
    ("a licence that does not apply to users assignable", [("(Get-MspProperty -InputObject $sku -Name 'appliesTo' -Default '') -eq 'User' -and ", "")], ["a licence that does not apply to users"], "only SKUs with target class User are assignable"),
    ("a suspended subscription assignable", [(" -and (Get-MspProperty -InputObject $sku -Name 'capabilityStatus' -Default '') -eq 'Enabled')", ")")], ["onboarding seed"], "a subscription that is not enabled is not assignable"),
    ("free units not subtracted", [("[int](Get-MspProperty -InputObject $prepaid -Name 'enabled' -Default 0) - [int]", "[int](Get-MspProperty -InputObject $prepaid -Name 'enabled' -Default 0) + [int]")], ["onboarding seed", "no free unit"], "a licence with every unit used has none free"),
    ("verification never waits", [("if ($i -gt 1) { Wait-MspInterval -Seconds $DelaySeconds }", "if ($false) { Wait-MspInterval -Seconds $DelaySeconds }")], ["mailbox when it appears late"], "a mailbox needs time"),
    ("verification never stops early", [("if (@($facts | Where-Object { $_.Status -ne 'Verified' }).Count -eq 0) { break }", "if ($false) { break }")], ["mailbox when it appears late"], "a verified report needs no more reads"),
    ("a failed read counted as readable", [("-Readable $false", "-Readable $true")], ["Unreadable"], "a read that failed proves nothing"),
    ("a failed step not reported as failed", [("if (@($Steps | Where-Object { $_.Status -eq 'Failed' }).Count -gt 0) { return 'Failed' }", "if ($false) { return 'Failed' }")], ["first failed step"], "a failed step is a failed run"),
    ("an unverified fact not reported as incomplete", [("if (@($Facts | Where-Object { $_.Status -ne 'Verified' }).Count -gt 0 -or $NotDone.Count -gt 0) { return 'Incomplete' }", "if ($NotDone.Count -gt 0) { return 'Incomplete' }")], ["did not take effect", "onboarding seed"], "only a verified fact is done"),
    ("what was left undone ignored", [("-or $NotDone.Count -gt 0) { return 'Incomplete' }", ") { return 'Incomplete' }")], ["dynamic group alone"], "a dynamic group left behind is not a complete offboarding"),
    ("an incomplete run logged as a success", [("'Incomplete' { 'failure' }", "'Incomplete' { 'success' }")], ["run log of a lifecycle run"], "the report counts what failed"),
    ("a refusal not logged", [("'Refused' { 'refused' }", "'Refused' { $null }")], ["run log of a lifecycle run"], "a refusal is a decision"),
])
mutations("runlog", [
    ("a bearer credential kept in the log", [("'(?i)\\b(bearer|basic)\\s+[A-Za-z0-9._~+/=-]{6,}'", "'(?i)\\b(nothing-matches)\\s+[A-Za-z0-9._~+/=-]{6,}'")], ["removes a credential"], "a log must hold no secret"),
    ("a secret assignment kept in the log", [("'(?i)\\b(password|passwd|secret|token|client_secret|api[_-]?key)\\s*[:=]\\s*\\S+'", "'(?i)\\b(nothing-matches)\\s*[:=]\\s*\\S+'")], ["removes a credential"], "a log must hold no secret"),
    ("control characters kept", [("'[\\x00-\\x1F\\x7F]+', ' '", "'[\\x00]+', ' '")], ["flattens line breaks"], "one record is one line"),
    ("a long text not cut", [("if ($clean.Length -gt $MaxLength) { $clean = $clean.Substring(0, $MaxLength) }", "")], ["cuts a long one"], "a record has a bounded size"),
    # not a guard: a null text is cast to an empty string by the parameter, so the early return is equivalent to the code after it
    ("a log written when no path is given", [("    if (-not $Path) { return }\n    $record", "    $record")], ["no path"], "a caller without a log pays nothing"),
    ("the folder is not created", [("if ($folder -and -not (Test-Path -LiteralPath $folder)) { $null = New-Item -ItemType Directory -Path $folder -Force }", "")], ["creates the folder"], "a log in a new folder must be writable"),
    ("a byte order mark written", [("[System.Text.UTF8Encoding]::new($false))\n}", "[System.Text.UTF8Encoding]::new($true))\n}")], ["one record per call"], "a JSON lines file starts with a brace"),
])
mutations("patch_private", [
    ("a software patch read by the OS field names", [("$nameField, $severityField = if ($Kind -eq 'Os') { 'name', 'severity' } else { 'title', 'impact' }", "$nameField, $severityField = 'name', 'severity'")], ["software patch by its title"], "a software patch has a title and an impact"),
    ("a matcher that needs only one list", [("if ($null -ne $severities -and @($severities | Where-Object { $_ -ieq $Severity }).Count -eq 0) { return $false }", "")], ["seed", "decides"], "every list a matcher holds must match"),
    ("a matcher that compares with case", [("@($types | Where-Object { $_ -ieq $Type }).Count -eq 0) { return $false }", "@($types | Where-Object { $_ -ceq $Type }).Count -eq 0) { return $false }")], ["decides"], "a type is matched without regard to case"),
    ("a blackout for another tier applied", [("if (@($b.tiers) -notcontains '*' -and @($b.tiers) -notcontains $Tier) { continue }", "")], ["blackout win"], "a blackout covers the tiers it names"),
    ("a blackout end not inclusive", [("$local -le $b.to", "$local -lt $b.to")], ["400 instants"], "both ends of a blackout are days off"),
])
mutations("decision", [
    ("blocked not tried first", [("if (@($rules.blocked | Where-Object", "if ($false -and @($rules.blocked | Where-Object")], ["decides", "beat an auto rule"], "a blocked patch is never allowed"),
    ("hold not tried before auto", [("elseif (@($rules.hold | Where-Object", "elseif ($false -and @($rules.hold | Where-Object")], ["decides", "beat an auto rule"], "a held patch waits for a person"),
    ("an unmatched patch allowed", [("$decision, $reason = 'Hold', 'no-rule'", "$decision, $reason = 'Allowed', 'no-rule'")], ["decides"], "a new patch type waits for a person"),
])
mutations("window", [
    ("a window end inclusive", [("$tod -ge $start -and $tod -lt $end)", "$tod -ge $start -and $tod -le $end)")], ["says", "400 instants"], "the end of a window is outside it"),
    ("a window start exclusive", [("$tod -ge $start -and $tod -lt $end)", "$tod -gt $start -and $tod -lt $end)")], ["says", "400 instants"], "the start of a window is inside it"),
    ("a window that crosses midnight forgotten the next morning", [("elseif (@($w.days) -contains $yesterdayName -and $tod -lt $end)", "elseif ($false)")], ["says", "400 instants"], "Tuesday night runs into Wednesday"),
    ("a blackout does not stop the window", [("    if (-not $blackout) {\n        foreach ($w in @($tierRow.Value.windows)) {", "    if ($true) {\n        foreach ($w in @($tierRow.Value.windows)) {")], ["blackout win", "400 instants"], "a freeze beats a window"),
    ("the next start may fall in a blackout", [("if (Get-MspBlackout -Policy $Policy -Tier $Tier -At $candidate) { continue }", "")], ["blackout win", "400 instants"], "the next window cannot be inside the freeze"),
    ("the earliest next start not chosen", [("if ($null -eq $next -or $candidate -lt $next) { $next = $candidate }", "if ($null -eq $next) { $next = $candidate }")], ["400 instants"], "the next window is the earliest one"),
    ("an unknown tier accepted", [("if ($null -eq $tierRow) { throw", "if ($false) { throw")], ["tier the policy does not have"], "a typo in a tier must stop the run"),
    ("the window offset ignored", [("$local = $At.ToOffset($offset)", "$local = $At.ToOffset([timespan]::Zero)")], ["says", "400 instants"], "a window is in the client's own time"),
])
mutations("ninja_device", [
    ("device ids not required to rise", [("if ($id -le $after -or -not $seen.Add($id)) {", "if ($false) {")], ["ids do not rise"], "a repeated first page would loop"),
    ("a short page taken for the last", [("if ($rows.Count -eq 0) { return }", "if ($rows.Count -lt $PageSize) { $rows; return }")], ["every device once across pages", "refuses a device list"], "the file gives no maximum page size, so only an empty page ends the list"),
])
mutations("ninja_patch", [
    ("the history read from the pending list", [('$route = if ($Installed) { "$word-patch-installs" } else { "$word-patches" }', '$route = "$word-patches"')], ["reads the pending list and the history"], "a patch is proved by the history"),
    ("the status filter not sent", [("if ($Status) { $query.status = $Status }", "")], ["reads the pending list and the history"], "a filter asked for must reach NinjaOne"),
    ("the software impact sent as a severity", [("$query[$(if ($Kind -eq 'Os') { 'severity' } else { 'impact' })] = $Severity", "$query['severity'] = $Severity")], ["reads the pending list and the history"], "a software patch has an impact, not a severity"),
])
mutations("ninja_maintenance_set", [
    ("the management scope not required", [("if (@($Session.Scope -split ' ') -notcontains 'management') { throw", "if ($false) { throw")], ["lacks the management scope"], "a read only session must not schedule maintenance"),
    ("an end before the start accepted", [("if ($End -le $from) { throw", "if ($false) { throw")], ["end that is not after the start"], "a window of no length is a mistake"),
    ("the start not sent when given", [("if ($PSBoundParameters.ContainsKey('Start')) { $body.start =", "if ($false) { $body.start =")], ["sets and cancels maintenance"], "a start asked for must reach NinjaOne"),
    ("WhatIf still sends", [("if (-not $PSCmdlet.ShouldProcess(\"device $DeviceId\", \"schedule maintenance until $($body.end)\")) { return }", "")], ["sends nothing under -WhatIf"], "-WhatIf means nothing is sent"),
])
mutations("ninja_maintenance_clear", [
    ("the management scope not required", [("if (@($Session.Scope -split ' ') -notcontains 'management') { throw", "if ($false) { throw")], ["lacks the management scope"], "a read only session must not cancel maintenance"),
    ("the cancel not read back", [("    return ($null -ne $device -and $null -eq (Get-MspProperty -InputObject $device -Name 'maintenance' -Default $null))", "    return $true")], ["sets and cancels maintenance", "leaves a maintenance window behind"], "a cancel is proved by a read"),
])
mutations("patching", [
    ("a scope check skipped", [("if (-not $hasScope) { $result.Outcome, $result.Reason = 'Refused', 'scope-missing' }", "if ($false) { $result.Outcome, $result.Reason = 'Refused', 'scope-missing' }")], ["no management scope"], "patching needs the management scope"),
    ("an unknown device not refused", [("if ($null -eq $device) { $result.Outcome, $result.Reason = 'Refused', 'device-not-found' }", "")], ["offline device and refuses a device"], "an unknown device is refused"),
    ("a patch the policy holds started because NinjaOne approved it", [("if ($violations.Count -gt 0) {", "if ($false) {")], ["policy holds", "seed"], "apply cannot leave a patch out, so it must not start"),
    ("nothing to apply still starts", [("elseif ($installable.Count -eq 0) {", "elseif ($false) {")], ["awaiting-approval"], "no approved patch is nothing to do"),
    ("a blackout does not stop the apply", [("elseif ($check.Blackout) {", "elseif ($false) {")], ["waits for the window"], "a freeze beats a window"),
    ("outside the window still starts", [("elseif (-not $check.InWindow) {", "elseif ($false) {")], ["waits for the window", "client tier"], "the apply starts inside the window only"),
    ("an offline device not skipped", [("elseif ($offline) {", "elseif ($false) {")], ["skips an offline device"], "an offline device cannot take an apply"),
    ("a patch only pending counted installable", [("$installable = @($pending | Where-Object { $_.Status -eq 'APPROVED' -and $_.Decision -eq 'Allowed' })", "$installable = @($pending | Where-Object { $_.Decision -eq 'Allowed' })")], ["awaiting-approval", "seed"], "the module cannot approve a patch"),
    ("the maintenance window not cancelled afterwards", [("if ($result.MaintenanceSet) {\n                    try { $result.MaintenanceCleared", "if ($false) {\n                    try { $result.MaintenanceCleared")], ["applies an approved patch", "seed"], "a window left open silences alerts"),
    ("verification attempts ignore the policy", [("for ($i = 1; $i -le [int]$policy.verifyAttempts; $i++) {", "for ($i = 1; $i -le 1; $i++) {")], ["checks again for a job that finishes late"], "a late job needs more than one look"),
    ("an install not required in the history", [("if ($unconfirmed.Count -gt 0) { $reasonNow = 'not-confirmed'; continue }", "")], ["left the pending list"], "a patch is installed when the history says so"),
    ("an unexpected install not noticed", [("if ($unexpected.Count -gt 0) {", "if ($false) {")], ["did not allow a failure"], "an install the policy did not allow is a breach"),
    ("a failed install called still pending", [("$reasonNow = if (@($remaining | Where-Object { $_.Status -eq 'FAILED' }).Count -gt 0) { 'install-failed' } else { 'still-pending' }", "$reasonNow = 'still-pending'")], ["opens a ticket when the apply fails", "seed"], "a failed install says so"),
    ("no ticket on failure", [("                if ($failure) {\n                    $result.Outcome, $result.Reason = 'PatchFailed', $failure", "                if ($false) {\n                    $result.Outcome, $result.Reason = 'PatchFailed', $failure")], ["opens a ticket when the apply fails"], "a failed patch run is a ticket"),
    ("an open ticket not reused", [("$existing = @($open | Where-Object", "$existing = @(@() | Where-Object")], ["adds a note to the open ticket"], "one failing device is one ticket"),
    ("a closed ticket reused", [("$t in @(Get-ConnectWiseTicket -Session $ConnectWiseSession -OpenOnly)", "$t in @(Get-ConnectWiseTicket -Session $ConnectWiseSession)")], ["adds a note to the open ticket"], "a closed ticket is not a failure in progress"),
    ("WhatIf starts the apply", [("elseif (-not $PSCmdlet.ShouldProcess(", "elseif ($false -and -not $PSCmdlet.ShouldProcess(")], ["under -WhatIf reads and decides"], "-WhatIf starts nothing"),
    ("no maintenance window set", [("if ($policy.setMaintenanceMode) {", "if ($false) {")], ["applies an approved patch"], "the policy asks for a maintenance window"),
    ("the run log not written", [("        if ($logResult) {\n            Write-MspRunLog", "        if ($false) {\n            Write-MspRunLog")], ["applies an approved patch"], "a patch run is logged"),
])
mutations("undo_patch", [
    ("a window already cleared cancelled again", [("-and (Get-MspProperty -InputObject $r -Name 'MaintenanceCleared' -Default $null) -ne $true) { $ids.Add", ") { $ids.Add")], ["cancels a maintenance window a run left behind"], "only a window left behind is cancelled"),
    # not a guard: -WhatIf also reaches Clear-NinjaDeviceMaintenance, which has its own ShouldProcess, so the outer one is redundant
])
mutations("cw_config_get", [
    ("a configuration id seen twice accepted", [("if (-not $seenIds.Add([int]$rowId)) {", "if ($false) {")], ["every configuration across pages"], "a loop must end"),
    ("a missing configuration an error", [("if ($response.StatusCode -eq 404) { return }", "")], ["puts the old values back"], "a missing configuration is nothing"),
])
mutations("cw_config_new", [
    ("a blank name accepted", [("if ([string]::IsNullOrWhiteSpace($Name)) {", "if ($false) {")], ["fix the stand-in refuses"], "a configuration needs a name"),
    ("the device identifier not sent", [("if ($PSBoundParameters.ContainsKey('DeviceIdentifier')) { $body.deviceIdentifier = $DeviceIdentifier }", "")], ["creates a missing configuration"], "the uid is how the two systems are linked"),
    ("the active flag not sent", [("if ($PSBoundParameters.ContainsKey('Active')) { $body.activeFlag = $Active }", "")], ["maps node class", "seed"], "a decommissioned device is inactive"),
])
mutations("cw_config_update", [
    ("nothing to patch accepted", [("if ($operations.Count -eq 0) { throw", "if ($false) { throw")], ["puts the old values back"], "an empty patch is a mistake"),
    ("the osType never patched", [("if ($PSBoundParameters.ContainsKey('OsType')) { $operations.Add", "if ($false) { $operations.Add")], ["creates a missing configuration and patches"], "a changed field must be sent"),
])
mutations("inventory_private", [
    ("a value table default ignored", [("$value = if ($null -ne $hit) { $hit.Value } else { Get-MspProperty -InputObject $Field -Name 'default' -Default '' }", "$value = if ($null -ne $hit) { $hit.Value } else { $raw }")], ["maps node class", "seed"], "an unlisted node class has a default"),
    ("a name not cut at the maximum", [("if ($null -ne $max -and $text.Length -gt [int]$max) { $text = $text.Substring(0, [int]$max) }", "")], ["maps node class"], "a configuration name holds 100 characters"),
    ("text compared without case", [("return ([string]$Desired -ceq [string]$Actual)", "return ([string]$Desired -eq [string]$Actual)")], ["seed"], "a name that differs by case differs"),
    ("a boolean read as text", [("if ($Desired -is [bool]) { return ($Actual -is [bool] -and $Actual -eq $Desired) }", "")], ["seed", "maps node class"], "false is not the text False"),
    ("the company difference not reported", [("if ($actualCompanyId -ne $CompanyId) {", "if ($false) {")], ["company difference"], "a device in another company is a mismatch"),
])
mutations("inventory", [
    ("the uid compared without case", [("([string](Get-MspProperty -InputObject $_ -Name 'deviceIdentifier' -Default '')) -ceq $uid", "([string](Get-MspProperty -InputObject $_ -Name 'deviceIdentifier' -Default '')) -eq $uid")], ["exact uid"], "the match key is exact"),
    ("an unmapped organization compared anyway", [("if ($null -eq $company -or -not $org) {", "if ($false) {")], ["Unmapped"], "a device with no company cannot be compared"),
    ("a duplicate not reported", [("foreach ($later in @($matching | Select-Object -Skip 1)) {", "foreach ($later in @()) {")], ["Duplicate"], "two records for one device is drift"),
    ("an extra outside the managed types reported", [("if (@($mapping.managedConfigurationTypeIds) -notcontains (Get-MspProperty -InputObject $type -Name 'id' -Default $null)) { continue }", "")], ["Extra"], "a printer record is not a missing device"),
    ("an extra of an unmapped company reported", [("if ($judgedCompanyIds -notcontains $companyId) { continue }", "")], ["Extra"], "another client's record is not ours"),
    ("software not compared without case", [("@($installed | Where-Object { $_ -ieq $r }).Count -eq 0", "@($installed | Where-Object { $_ -ceq $r }).Count -eq 0")], ["missing and forbidden software"], "a product name is matched without regard to case"),
    ("forbidden software not reported", [("$row.SoftwareForbidden = @(@($mapping.software.forbidden) | Where-Object { $f = $_; @($installed | Where-Object { $_ -ieq $f }).Count -gt 0 })", "$row.SoftwareForbidden = @()")], ["missing and forbidden software"], "a forbidden product is drift"),
    ("a fix that only changes the company attempted", [("if ($row.Kind -eq 'Mismatch' -and $fixable.Count -eq 0) {", "if ($false) {")], ["reports a company difference and never fixes it"], "a company move is not an automatic fix"),
    ("the read back not required", [("$row.FixVerified = ($null -ne $back -and @(Get-MspConfigurationDifference", "$row.FixVerified = ($true -or @(Get-MspConfigurationDifference")], ["trusts the read back"], "a fix is proved by a read"),
    ("the uid not checked on the read back", [("([string](Get-MspProperty -InputObject $back -Name 'deviceIdentifier' -Default '')) -ceq $row.DeviceUid)", "$true)")], ["seed"], "a created record must carry the uid"),
    ("WhatIf writes", [("if (-not $PSCmdlet.ShouldProcess(\"$($row.Client): $($row.DeviceName)\",", "if ($false -and -not $PSCmdlet.ShouldProcess(\"$($row.Client): $($row.DeviceName)\",")], ["under -WhatIf writes nothing"], "-WhatIf writes nothing"),
    ("an organization filter ignored", [("$OrganizationId -contains [int](Get-MspProperty -InputObject $_ -Name 'organizationId' -Default 0)", "$true")], ["seed"], "a client filter must narrow the devices"),
    ("the summary counts every row as ok", [("Ok = @($g | Where-Object Kind -EQ 'Ok').Count;", "Ok = $g.Count;")], ["summarises per client"], "a summary counts what it says"),
])
mutations("undo_inventory", [
    ("a created configuration deleted instead of deactivated is not what the undo does", [("Update-ConnectWiseConfiguration -Session $ConnectWiseSession -Id $id -Active $false -Confirm:$false", "Update-ConnectWiseConfiguration -Session $ConnectWiseSession -Id $id -Active $true -Confirm:$false")], ["puts the old values back"], "an undone creation is inactive"),
    # not a guard: when the read back is empty the field loop that follows judges the old values missing too, so the line above it cannot change the answer
    ("a fix that was never made undone", [("if ($action -notin 'Created', 'Updated') { return }", "")], ["skips rows that were not fixed"], "only a fix made is undone"),
])
mutations("report", [
    ("a skipped record counted as an attempt", [("$attempts = @($all | Where-Object { $_.Result -in 'success', 'failure' })", "$attempts = @($all)")], ["counts a known log by hand", "seed"], "an attempt is a try, not a decision"),
    ("the success rate rounded to nearest", [("[int][math]::Floor(100 * $Part / $Whole)", "[int][math]::Round(100 * $Part / $Whole)")], ["counts a known log by hand", "seed"], "a percentage is rounded down"),
    ("a failed alert not counted as ticketed", [("$ticketed = @($alertRows | Where-Object Result -In 'ticketed', 'failure', 'unchanged').Count", "$ticketed = @($alertRows | Where-Object Result -In 'ticketed', 'unchanged').Count")], ["counts a known log by hand", "seed"], "an alert that failed went to a ticket"),
    ("minutes counted for a failure", [("foreach ($s in $successes) {", "foreach ($s in $attempts) {")], ["adds up the minutes", "seed"], "a failed action saved no time"),
    ("an unpriced action not named", [("if ($null -eq $row) { $null = $unpriced.Add($s.Action) } else { $minutes += [int]$row.Value }", "if ($null -eq $row) { } else { $minutes += [int]$row.Value }")], ["adds up the minutes", "seed"], "an action with no figure is named, not counted as zero silently"),
    ("a target met with too little data", [("$status = if (-not $Enough) { 'NoData' } elseif", "$status = if ($false) { 'NoData' } elseif")], ["judges each service level", "seed"], "100 percent of nine is not enough data"),
    ("a target met below it", [("elseif ($Actual -ge $Target) { 'Met' }", "elseif ($Actual -gt $Target) { 'Met' }")], ["judges each service level", "seed"], "exactly the target is met"),
    ("a damaged line stops the report", [("try { $r = ConvertFrom-Json -InputObject $line -ErrorAction Stop } catch { $skippedLines++; continue }", "$r = ConvertFrom-Json -InputObject $line -ErrorAction Stop")], ["counts a known log by hand"], "a damaged line is counted and skipped"),
    ("the since limit ignored", [("if ($PSBoundParameters.ContainsKey('Since') -and $at -lt $Since) { continue }", "")], ["inside -Since and -Until"], "a window of time must narrow the report"),
    ("the until limit inclusive", [("if ($PSBoundParameters.ContainsKey('Until') -and $at -ge $Until) { continue }", "if ($PSBoundParameters.ContainsKey('Until') -and $at -gt $Until) { continue }")], ["inside -Since and -Until"], "the end of a window is outside it"),
    ("a rate written to Prometheus with no data", [("if ($null -ne $rate) { $lines.Add(\"msp_automation_success_rate_percent $rate\") }", "$lines.Add(\"msp_automation_success_rate_percent $rate\")")], ["leaves a rate out when there is no data"], "no data is not zero"),
    ("the slo gauge written for no data", [("foreach ($l in $sloLines) { if ($l.Status -ne 'NoData') {", "foreach ($l in $sloLines) { if ($true) {")], ["Prometheus text format"], "a target not judged is not 0"),
    ("a missing log not an error", [("if (-not (Test-Path -LiteralPath $LogPath)) { throw", "if ($false) { throw")], ["refuses a file that is malformed"], "a missing log is not an empty report"),
])
mutations("rules_onboarding", [
    ("technician gets no mailbox check", [('"mailbox": true,\n      "groups": [\n        { "id": "7a3c5e10-0001-4c00-8000-000000000001", "name": "All staff" },\n        { "id": "7a3c5e10-0001-4c00-8000-000000000002", "name": "Helpdesk" }', '"mailbox": false,\n      "groups": [\n        { "id": "7a3c5e10-0001-4c00-8000-000000000001", "name": "All staff" },\n        { "id": "7a3c5e10-0001-4c00-8000-000000000002", "name": "Helpdesk" }')], ["mailbox when it appears late", "onboarding seed"], "a technician has a mailbox"),
    ("the legal hold group no longer kept", [('"keepGroups": ["7a3c5e10-0001-4c00-8000-000000000005"]', '"keepGroups": []')], ["blocks, revokes", "offboarding seed"], "a legal hold group is never removed"),
    ("the break glass user no longer protected", [('"protectedUsers": ["breakglass@acme.example"]', '"protectedUsers": []')], ["protected user"], "an emergency account is never offboarded"),
    ("the offboarding order reversed", [('"steps": ["block-sign-in", "revoke-sessions", "remove-licenses", "remove-groups"]', '"steps": ["remove-groups", "remove-licenses", "revoke-sessions", "block-sign-in"]')], ["blocks, revokes"], "sign in is blocked first"),
    ("the default usage location changed", [('"defaultUsageLocation": "US"', '"defaultUsageLocation": "PH"')], ["creates the user"], "the rules file decides the default"),
])
mutations("rules_patch", [
    ("a hold rule for drivers removed", [('{ "types": ["FEATURE_PACKS", "DRIVERS"] }, ', "")], ["decides", "seed"], "a driver waits for a person"),
    ("the preview block removed", [('"blocked": [ { "types": ["PREVIEW_UPDATES"] } ]', '"blocked": []')], ["decides", "seed"], "a preview update is blocked"),
    ("the platinum window moved", [('"days": ["Sat"], "start": "01:00", "end": "05:00", "utcOffsetMinutes": 480', '"days": ["Sat"], "start": "02:00", "end": "05:00", "utcOffsetMinutes": 480')], ["says", "400 instants"], "the window is the contract's"),
    ("the holiday freeze removed", [('{ "tiers": ["*"], "from": "2026-12-24", "to": "2026-12-26", "utcOffsetMinutes": 0, "reason": "holiday" }', '{ "tiers": ["*"], "from": "2026-12-24", "to": "2026-12-23", "utcOffsetMinutes": 0, "reason": "holiday" }')], ["blackout", "when it loads"], "a freeze with no days is refused when it loads"),
    ("verification gets one look", [('"verifyAttempts": 3,\n  "verifyDelaySeconds": 30', '"verifyAttempts": 1,\n  "verifyDelaySeconds": 30')], ["finishes late", "seed"], "a late job needs more than one look"),
    ("no maintenance window set by default", [('"setMaintenanceMode": true', '"setMaintenanceMode": false')], ["applies an approved patch"], "the policy asks for the window"),
    ("failed patches no longer counted as pending", [('"pendingStatuses": ["PENDING", "APPROVED", "FAILED"]', '"pendingStatuses": ["PENDING", "APPROVED"]')], ["apply fails", "seed"], "a failed patch is still not installed"),
    ("the ticket priority changed", [('"priorityId": 2,\n    "defaultCompany"', '"priorityId": 3,\n    "defaultCompany"')], ["apply fails"], "a failed patch run is priority 2"),
])
mutations("rules_inventory", [
    ("the osType value table changed", [('"WINDOWS_SERVER": "Windows Server", "WINDOWS_WORKSTATION"', '"WINDOWS_SERVER": "Server", "WINDOWS_WORKSTATION"')], ["seed", "reports Ok"], "a server is a Windows Server"),
    ("decommissioned devices stay active", [('"values": { "DECOMMISSIONED": false }', '"values": { "DECOMMISSIONED": true }')], ["maps node class", "seed"], "a decommissioned device is inactive"),
    ("the name limit raised", [('"cw": "name", "maxLength": 100', '"cw": "name", "maxLength": 120')], ["maps node class", "seed"], "a name holds 100 characters"),
    ("the forbidden software emptied", [('"forbidden": ["Torrent Client"]', '"forbidden": []')], ["missing and forbidden software"], "a torrent client is forbidden"),
    ("a managed type dropped", [('"managedConfigurationTypeIds": [1, 2]', '"managedConfigurationTypeIds": [1]')], ["seed", "reports Ok"], "workstations are managed"),
])
mutations("rules_slo", [
    ("the success target lowered", [('"successRateTarget": 95', '"successRateTarget": 90')], ["judges each service level", "seed"], "the target is 95"),
    ("the minimum attempts lowered", [('"minAttempts": 10', '"minAttempts": 5')], ["judges each service level", "seed"], "ten attempts are needed to judge"),
])
mutations("rules_minutes", [
    ("the minutes for an onboarding changed", [('"onboard-user": 45', '"onboard-user": 30')], ["counts what a remediation run"], "the table is the assumption"),
    ("the minutes for a patch changed", [('"patch-device": 20', '"patch-device": 25')], ["adds up the minutes", "counts what a remediation run"], "the table is the assumption"),
])
mutations("ninjaone", [
    ("a 404 on one device is an error", [("if ($AllowNotFound -and $response.StatusCode -eq 404) { return $null }", "")], ["is $null"], "a missing device is nothing, not an error"),
    ("the expected statuses ignored", [("if ($response.StatusCode -notin $Expect) {", "if ($response.StatusCode -lt 200) {")], ["Clients", "alert"], "an answer the call does not expect is an error"),
])

mutations("graph_connect", [
    ("a host nobody named accepted", [("if ($hostName -notin @('graph.microsoft.com', '127.0.0.1', 'localhost') -and $hostName -notin $AllowedHost) {", "if ($false) {")], ["a host it was not given"], "a token must not go to a host nobody named"),
    ("an empty token accepted", [("if ($Token.Length -eq 0) {", "if ($false) {")], ["empty token"], "a session with no token fails every call"),
])
mutations("graph_user", [
    ("a missing user an error", [("if ($response.StatusCode -eq 404) { return $null }", "if ($response.StatusCode -eq 999) { return $null }")], ["gives $null for a user"], "a user that is not there is nothing"),
    ("select not sent", [("if ($Select.Count -gt 0) { $query['$select'] = ($Select -join ',') }", "")], ["default properties unless"], "Graph returns a default set unless $select names more"),
])
mutations("onboarding", [
    ("an unknown role not refused", [("if ($null -eq $roleRow) { return & $refuse 'unknown-role' }", "")], ["an unknown role"], "a role the rules file lacks has no licences or groups"),
    ("a bad usage location not refused", [("if ($location -notmatch '^[A-Za-z]{2}$') { return & $refuse 'bad-usage-location' }", "")], ["usage location that is not two letters"], "Graph needs a two letter country code"),
    ("an existing user not refused", [("if ($null -ne $existing) { return & $refuse 'already-exists' }", "")], ["a user that already exists"], "an onboarding must not touch an existing user"),
    ("a missing manager not refused", [("if ($null -eq $manager) { return & $refuse 'manager-not-found' }", "")], ["manager that does not exist"], "a manager that is not there cannot be set"),
    ("an unknown licence not refused", [('if ($null -eq $sku) { return & $refuse "unknown-sku:$part" }', "")], ["a licence the tenant does not have", "a licence that does not apply"], "a licence the tenant lacks cannot be assigned"),
    ("a licence with no free unit not refused", [("if ($sku.Free -lt 1) { return & $refuse", "if ($false) { return & $refuse")], ["no free unit"], "assignLicense would fail half way"),
    ("a failed step does not stop the run", [("if ($step.Status -eq 'Failed') { $stopped = $true }", "")], ["first failed step"], "a run that failed must not go on writing"),
    ("rollback ignored", [("if ($failedStep -and $RollbackOnFailure) {", "if ($false) {")], ["RollbackOnFailure"], "-RollbackOnFailure undoes what was done"),
    ("the report skipped", [("if ($userId -and -not $failedStep) {", "if ($false) {")], ["did not take effect", "reports every fact as read back"], "nothing is done until it is read back"),
    ("the mailbox never read", [("-Mailbox:([bool]$roleRow.Value.mailbox)", "-Mailbox:$false")], ["mailbox when it appears late", "onboarding seed"], "a mailbox is proved by reading its settings"),
    ("the account created blocked", [("accountEnabled = $true; displayName", "accountEnabled = $false; displayName")], ["creates the user"], "a new user can sign in"),
    ("the usage location not sent", [("usageLocation = $location; passwordProfile", "passwordProfile")], ["creates the user"], "a licence needs a usage location"),
    ("WhatIf writes", [("if (-not $PSCmdlet.ShouldProcess($UserPrincipalName, \"onboard as $Role ($($plan.Count) steps)\")) {", "if ($false) {")], ["-WhatIf reads, plans and writes nothing"], "-WhatIf writes nothing"),
])
mutations("offboarding", [
    ("a protected user not refused", [("if (@($rules.offboarding.protectedUsers) -contains $UserPrincipalName) { return & $refuse 'protected-user' }", "")], ["a protected user and changes nothing"], "an emergency account is never offboarded"),
    ("a protected user named by id not refused", [("if (@($rules.offboarding.protectedUsers) -contains $state.UserPrincipalName) { return & $refuse 'protected-user' }", "")], ["protected user named by id"], "an id names the same account"),
    ("an unknown user not refused", [("if (-not $state.Found) { return & $refuse 'not-found' }", "")], ["a user that does not exist"], "an unknown user is refused"),
    ("an offboarded user offboarded again", [("if (-not $state.Enabled -and $state.DirectLicenses.Count -eq 0 -and $state.InheritedLicenses.Count -eq 0 -and $removable.Count -eq 0) {", "if ($false) {")], ["already offboarded"], "an offboarded user needs nothing"),
    ("licences removed when there are none", [("Run = ($state.DirectLicenses.Count -gt 0); Why = 'no-direct-licences'", "Run = $true; Why = 'no-direct-licences'")], ["offboarding seed"], "no licence to remove is no step"),
    ("sign in blocked again", [("Run = [bool]$state.Enabled; Why = 'already-blocked'", "Run = $true; Why = 'already-blocked'")], ["offboarding seed"], "a blocked account is not blocked twice"),
    ("a kept group removed", [("$removable = @($state.Groups | Where-Object { $keep -notcontains $_.Id })", "$removable = @($state.Groups)")], ["blocks, revokes"], "a legal hold group stays"),
    ("a dynamic group removal attempted", [("Run = (-not $g.Dynamic); Why = 'dynamic-membership'", "Run = $true; Why = 'dynamic-membership'")], ["dynamic group alone"], "a dynamic group cannot lose a member"),
    ("the snapshot not saved", [("    if ($SnapshotPath) {\n        $folder", "    if ($false) {\n        $folder")], ["saves the snapshot before changing anything"], "an undo needs the snapshot"),
    ("sessions not read back", [("-and $a -gt $b", "-and $true")], ["valid-from time did not move"], "a revoke is proved by the time moving"),
    ("every inherited licence expected gone", [("$inheritedGone = @($state.InheritedLicenses | Where-Object { $removedGroups -contains $_.GroupId } | ForEach-Object { $_.SkuId })", "$inheritedGone = @($state.InheritedLicenses | ForEach-Object { $_.SkuId })")], ["offboarding seed"], "a licence from a kept group stays"),
    ("WhatIf writes", [("if (-not $PSCmdlet.ShouldProcess($state.UserPrincipalName, \"offboard ($($runnable.Count) steps)\")) {", "if ($false) {")], ["reads and plans and writes nothing"], "-WhatIf writes nothing"),
])
mutations("undo_onboarding", [
    ("nothing to undo undone anyway", [("if (-not $userId -or @($changes | Where-Object { $_.Kind -eq 'user' }).Count -eq 0) {", "if ($false) {")], ["nothing to undo for a refused onboarding"], "a refused onboarding changed nothing"),
    ("groups removed in the order they were added", [("[array]::Reverse($groupIds)", "")], ["removes what the onboarding added"], "an undo goes backwards"),
    ("licences removed when none were added", [("if ($skuIds.Count -gt 0) { $plan.Add('remove-licenses') }", "$plan.Add('remove-licenses')")], ["onboarding seed"], "no licence added is none to remove"),
    ("the manager said to be cleared", [("if (@($changes | Where-Object { $_.Kind -eq 'manager' }).Count -gt 0) { $info += 'manager-not-removable' }", "")], ["removes what the onboarding added"], "the saved pages have no call that clears a manager"),
    ("WhatIf writes", [("if (-not $PSCmdlet.ShouldProcess($upn, \"undo the onboarding ($($plan.Count) steps)\")) {", "if ($false) {")], ["under -WhatIf changes nothing"], "-WhatIf writes nothing"),
])
mutations("undo_offboarding", [
    ("a snapshot of another version accepted", [("if ((Get-MspProperty -InputObject $Snapshot -Name 'Version' -Default 0) -ne 1 -or", "if ($false -or")], ["not version 1"], "a snapshot the module does not know is not restored"),
    ("a missing user not refused", [("if (-not $now.Found) { return & $refuse 'not-found' }", "")], ["no longer exists"], "a deleted user cannot be restored"),
    ("licences already held added again", [("Where-Object { $heldNow -notcontains [string]$_.skuId }", "Where-Object { $true }")], ["offboarding seed"], "a licence held is not assigned twice"),
    ("a dynamic group added back", [("Where-Object { -not [bool]$_.dynamic -and $memberNow -notcontains [string]$_.id }", "Where-Object { $memberNow -notcontains [string]$_.id }")], ["offboarding seed"], "a dynamic group takes no manual member"),
    ("the account enabled when it was never blocked", [("if ($wasEnabled -and -not $now.Enabled) { $plan.Add('enable-account') }", "if ($wasEnabled) { $plan.Add('enable-account') }")], ["offboarding seed"], "an enabled account is not enabled again"),
    ("WhatIf writes", [("if (-not $PSCmdlet.ShouldProcess($upn, \"undo the offboarding ($($plan.Count) steps)\")) {", "if ($false) {")], ["under -WhatIf changes nothing"], "-WhatIf writes nothing"),
])


# every check of the rules file loader (data/*.json), each broken one at a time: the guard is the line with its condition replaced by $true
def _datafile_guards() -> list[tuple]:
    path = MOD / "Private" / "DataFiles.ps1"
    if not path.exists():
        return []
    rows = []
    kinds = {"onboarding": [TESTS + "Lifecycle.Tests.ps1"], "patch": [TESTS + "Patch.Tests.ps1"], "inventory": [TESTS + "Inventory.Tests.ps1"], "slo": [TESTS + "Observability.Tests.ps1"],
             "timesaved": [TESTS + "Observability.Tests.ps1"]}
    current = "patch"      # the helper functions above the loader belong to the patch policy
    for line in path.read_text(encoding="utf-8").replace("\r\n", "\n").splitlines():
        text = line.strip()
        for kind in kinds:
            if text == "'%s' {" % kind:
                current = kind
        if "Assert-MspCondition (" not in text or text.startswith("function") or text.startswith("param"):
            continue
        message = text.rsplit(") ", 1)[-1].strip("'\" ")[:48]
        suites = TESTS_ALL_RULES if "-Name 'version'" in text else kinds[current]
        start = text.index("Assert-MspCondition (")
        _, _, tail = text[start:].rpartition(") ")      # the condition is everything up to the last closing parenthesis before the message text
        rows.append(("a rules file check is off: " + message, [(text, text[:start] + "Assert-MspCondition $true " + tail)],
                     ["when it loads", "loads a good file", "refuses"], "a bad edit of a rules file must be found when it loads", "", suites))
    return rows


mutations("datafiles", _datafile_guards())


# tests written after the first full mutation run, each for a guard that nothing pinned: the failing test a guard names may be the one that was added for it
ALSO_KILLED_BY = {
    "a suspended subscription assignable": ["subscription is suspended"],
    "the earliest next start not chosen": ["names the earliest next start"],
    "the software impact sent as a severity": ["software patch filter as its impact"],
    "the cancel not read back": ["still shows it"],
    "a configuration id seen twice accepted": ["given twice"],
    "a missing configuration an error": ["reads one configuration by id"],
    "a blank name accepted": ["refuses a blank name"],
    "nothing to patch accepted": ["refuses a blank name"],
    "text compared without case": ["compares a name with case"],
    "a boolean read as text": ["compares a boolean only"],
    "the uid not checked on the read back": ["lost the device identifier"],
    "a managed type dropped": ["workstation type"],
    "the expected statuses ignored": ["missing device as an error"],
    "a protected user not refused": ["before it reads anything"],
    "licences removed when none were added": ["added none"],
    "licences already held added again": ["second time"],
    "a dynamic group added back": ["no longer in"],
    "the account enabled when it was never blocked": ["second time"],
}
MUTATIONS[:] = [(t, n, e, x + ALSO_KILLED_BY.get(n, []), w, f, su) for t, n, e, x, w, f, su in MUTATIONS]


# ---------------------------------------------------------------------- the Windows lab's pure parts (msp-powershell/lab: config, users, answer file, QEMU line, SNTP)
LAB = ROOT / "msp-powershell" / "lab"
TARGETS["windows_args"] = (MOD / "Private" / "Remediation.ps1", [TESTS + "WindowsAction.Tests.ps1"])
mutations("windows_args", [
    ("the service argument is returned as a bare string", [("return , $list", "return $list")], ["is an array holding the service name", "is an empty array for"],
     "an if expression unrolled the one element array and the first real run asked for a service named 'S'"),
    ("restart-service gets no service argument", [("if ($Action -eq 'restart-service') { $list = @($Service) }", "")], ["is an array holding the service name"], "the action would run on no service"),
    ("an action that takes no argument is given the service", [("if ($Action -eq 'restart-service') { $list = @($Service) }", "$list = @($Service)")], ["is an empty array for"], "reset-dns must not receive a service name"),
])
TARGETS.update({
    "lab_config": (LAB / "guest" / "LabConfig.Lib.ps1", [TESTS + "WindowsLab.Tests.ps1"]),
    "lab_host": (LAB / "WindowsLab.Lib.ps1", [TESTS + "WindowsLab.Tests.ps1"]),
    "lab_vmstatus": (LAB / "LabVmStatus.Lib.ps1", [TESTS + "WindowsLab.Tests.ps1"]),
})
mutations("lab_config", [
    ("an address with a wrong octet count accepted", [("if ($parts.Count -ne 4) { throw", "if ($false) { throw")], ["refuses <bad>", "refuses 10.0.2"], "an address must have four octets"),
    ("an octet above 255 accepted", [("-or [int]$part -gt 255) { throw", ") { throw")], ["refuses <bad>", "refuses 10.0.2.256"], "an octet is at most 255"),
    ("reverse zone prefix not checked", [("if ($Network -notmatch '^(\\d{1,3})", "if ($false -and $Network -notmatch '^(\\d{1,3})")], ["refuses a reverse zone that is not a /8"], "a /25 has no in-addr.arpa zone of its own"),
    ("forest name need not be a .test name", [("if ($config.forest.name -cnotmatch", "if ($false -and $config.forest.name -cnotmatch")], ["a forest name that is not a .test name"], "the lab domain must never collide with a real one"),
    ("computer name length not checked", [("if ($config.computerName -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{0,14}$' -or", "if ($false -or")], ["a computer name longer than 15"], "a NetBIOS name is at most 15 characters"),
    ("computer name may equal the NetBIOS domain", [("if ($config.computerName -eq $config.forest.netbios) {", "if ($false) {")], ["a NetBIOS domain name equal to the computer name"], "the two names would collide"),
    ("gateway may be outside the subnet", [("if ($problems.Count -eq 0 -and -not (Test-LabIpInSubnet -Address $net.gateway", "if ($false -and -not (Test-LabIpInSubnet -Address $net.gateway")], ["a gateway outside the guest subnet"], "an unreachable gateway breaks the guest's route out"),
    ("CNAME may point outside the zone", [("elseif (-not ([string]$r.target).EndsWith($zoneSuffix)) {", "elseif ($false) {")], ["a CNAME that points outside the zone"], "the zone cannot answer for another zone's names"),
    ("CNAME target may lack the closing dot", [("if (-not ([string]$r.target).EndsWith('.')) {", "if ($false) {")], ["a CNAME target without the closing dot"], "DNS would append the zone name a second time"),
    ("CNAME may point at a name with no A record", [("if (-not $seenA.ContainsKey($targetHost)) {", "if ($false) {")], ["a CNAME that points at a name with no A record"], "a dangling alias resolves to nothing"),
    ("an A record may be listed twice", [("if ($seenA.ContainsKey($r.name)) {", "if ($false) {")], ["an A record listed twice"], "two A records make round robin by accident"),
    ("PTR may sit outside its reverse zone", [("if (-not (Test-LabIpInSubnet -Address $p.address -Network $base -PrefixLength $prefix)) {", "if ($false) {")], ["a PTR address outside its reverse zone"], "the zone would not hold the record"),
    ("DHCP range may leave the scope network", [("if (-not (& $inScope $scope.startRange) -or -not (& $inScope $scope.endRange)) {", "if ($false) {")], ["a DHCP range outside its scope network"], "the server cannot lease addresses of another network"),
    ("DHCP range may start after it ends", [("if ($start -ge $end) {", "if ($false) {")], ["a DHCP range that starts after it ends"], "an empty range hands out nothing"),
    ("an exclusion may leave the range", [("if ($xs -lt $start -or $xe -gt $end) {", "if ($false) {")], ["an exclusion outside the range"], "an exclusion outside the range excludes nothing"),
    ("a reservation may sit inside an exclusion", [("if ($n -ge $pair[0] -and $n -le $pair[1]) {", "if ($false) {")], ["a reservation inside an exclusion"], "the server refuses such a reservation"),
    ("a reservation may be outside the scope", [("if (-not (& $inScope $res.ipAddress)) {", "if ($false) {")], ["a reservation outside the scope"], "the server refuses such a reservation"),
    ("a reservation client id need not be a MAC", [("if ($res.clientId -notmatch", "if ($false -and $res.clientId -notmatch")], ["a reservation whose client id is not a MAC address"], "the client id is how the reservation is matched"),
    ("an OU may come before its parent", [("if ($ou.path -and -not $ouPaths.ContainsKey([string]$ou.path)) {", "if ($false) {")], ["an OU listed before its parent"], "creating a child needs its parent to exist"),
    ("a GPO may be linked to an OU that does not exist", [("if ($link -ne 'DOMAIN' -and $link -ne 'Domain Controllers' -and -not $ouPaths.ContainsKey([string]$link)) {", "if ($false) {")], ["a GPO linked to an OU that does not exist"], "New-GPLink would fail at run time"),
    ("a GPO may set nothing", [("if (@($gpo.registry).Count -eq 0) {", "if ($false) {")], ["a GPO that sets nothing"], "an empty GPO proves nothing"),
    ("a GPO value type is not checked", [("if ($setting.type -notin 'String', 'DWord', 'ExpandString', 'MultiString', 'QWord') {", "if ($false) {")], ["a GPO value of an unsupported type"], "Set-GPRegistryValue takes only these types"),
    ("a GPO key hive is not checked", [("if ($setting.key -notmatch '^HK(LM|CU)\\\\') {", "if ($false) {")], ["a GPO key outside HKLM and HKCU"], "a GPO writes machine or user policy only"),
    ("a group may sit in an OU that does not exist", [("if (-not $ouPaths.ContainsKey([string]$g.ou)) {", "if ($false) {")], ["a group in an OU that is not in the tree"], "New-ADGroup would fail at run time"),
    ("the lockout window may exceed the duration", [("if ([int]$pol.lockoutObservationMinutes -gt [int]$pol.lockoutDurationMinutes) {", "if ($false) {")], ["a lockout observation window longer"], "Windows refuses such a policy"),
    ("a user account name need not be valid", [("if ($sam -cnotmatch", "if ($false -and $sam -cnotmatch")], ["refuses an account name with a capital letter", "refuses an account name that is too long"], "the account name is the logon name"),
    ("a repeated account name accepted", [("if ($seen.ContainsKey($sam)) {", "if ($false) {")], ["refuses an account name that appears twice"], "the second row would silently overwrite the first"),
    ("a user may name an OU that does not exist", [("if (-not $ouPaths.ContainsKey([string]$row.Ou)) {", "if ($false) {")], ["an OU that is not in the tree"], "New-ADUser would fail at run time"),
    ("a user may name a group lab.json does not declare", [("if (-not $groupNames.ContainsKey($g)) {", "if ($false) {")], ["a group lab.json does not declare"], "the membership would fail at run time"),
    ("a user may have no surname", [("if (-not $row.GivenName -or -not $row.Surname) {", "if ($false) {")], ["a missing surname"], "the display name is built from both"),
    ("a missing user is not reported", [("[pscustomobject]@{ SamAccountName = $e.SamAccountName; Status = 'Missing';", "[pscustomobject]@{ SamAccountName = $e.SamAccountName; Status = 'Verified';")], ["names a missing account"], "a missing account must be reported"),
    ("a wrong OU is not reported", [("if ([string]$a.Ou -ne [string]$e.Ou) {", "if ($false) {")], ["names each kind of mismatch: OU"], "a user in the wrong OU gets the wrong policies"),
    ("the enabled flag is not compared", [("if ([bool]$a.Enabled -ne $shouldBeEnabled) {", "if ($false) {")], ["names each kind of mismatch: enabled flag", "treats the disabled contractor"], "a disabled account that is enabled is a finding"),
    ("a wrong title is not reported", [("if ([string]$a.Title -ne [string]$e.Title) {", "if ($false) {")], ["names each kind of mismatch: title"], "attributes drift too"),
    ("a wrong department is not reported", [("if ([string]$a.Department -ne [string]$e.Department) {", "if ($false) {")], ["names each kind of mismatch: department"], "attributes drift too"),
    ("a wrong group list is not reported", [("if (($have -join ';') -ne ($want -join ';')) {", "if ($false) {")], ["names each kind of mismatch: a missing group"], "access follows group membership"),
    ("an account of another origin is reported as extra", [("-and [string]$a.Tag -eq $Tag) {", "-and $true) {")], ["reports an extra account only when it carries the seed tag"], "accounts the seed never made are not its business"),
    ("the report is Complete with an extra account", [("-and $mismatch -eq 0 -and $extra -eq 0) { 'Complete' }", "-and $mismatch -eq 0) { 'Complete' }")], ["reports an extra account only when it carries the seed tag"], "an extra account makes the run incomplete"),
    ("line endings change the seed hash", [(".Replace(\"`r`n\", \"`n\")", "")], ["hashes the same text the same way whatever the line endings"], "the pin must hold on Windows and Linux"),
])
mutations("lab_host", [
    ("the answer file does not escape the password", [("$pw = [System.Security.SecurityElement]::Escape($plain)", "$pw = $plain")], ["carries a password with XML special characters"], "a password with an ampersand would break the XML"),
    ("the answer file ignores the image index", [("<Value>$ImageIndex</Value>", "<Value>2</Value>")], ["names the computer, the image"], "the wrong image installs"),
    ("the answer file does not wipe the disk", [("<WillWipeDisk>true</WillWipeDisk>", "<WillWipeDisk>false</WillWipeDisk>")], ["names the computer, the image"], "an unattended install must start from an empty disk"),
    ("the secret file may hold a short password", [("if ($line.Length -lt 12) {", "if ($false) {")], ["refuses a short one"], "a lab password still needs length"),
    ("the secret file NAME=value form is not read", [("if ($line -match '^[A-Z_]+=(.+)$') { $line = $Matches[1] }", "")], ["reads a NAME=value line"], "the stored file uses that form"),
    ("WinRM is forwarded on every interface", [("hostfwd=tcp:127.0.0.1:${WinRmPort}-:5986", "hostfwd=tcp::${WinRmPort}-:5986")], ["forwards only the WinRM and RDP ports, bound to 127.0.0.1"], "the guest must not be reachable from the network"),
    ("the install disc is always attached", [("if ($IsoPath) {", "if ($true) {")], ["attaches the install disc and the answer disc only when given them"], "a started guest does not need the install disc"),
    ("the disk is not tried first", [("'ide-hd,drive=disk0,bus=ide.0,bootindex=1'", "'ide-hd,drive=disk0,bus=ide.0,bootindex=3'")], ["attaches the install disc and the answer disc only when given them"], "after the install the disk must boot before the disc"),
    ("whpx asks for the user space interrupt controller", [("'whpx,kernel-irqchip=on'", "'whpx,kernel-irqchip=off'")], ["asks for the Windows Hypervisor Platform"], "with the user space controller Windows Server hangs at its boot logo here"),
    ("the guest clock is set from the host's local time", [("'-rtc', 'base=utc,clock=host'", "'-rtc', 'base=localtime,clock=host'")], ["gives the guest the host UTC time as its real time clock"], "the guest clock jumped by the host's offset during the promotion"),
    ("the guest restart is not left to the lab", [("'-no-reboot', ", "")], ["lets QEMU exit when Windows restarts"], "a restart inside one QEMU process stopped the guest with a WHPX exit"),
    ("the monitor listens on every interface", [("\"tcp:127.0.0.1:${MonitorPort},server=on,wait=off\"", "\"tcp::${MonitorPort},server=on,wait=off\"")], ["keeps the monitor on the loopback address"], "the monitor can run any command on the guest"),
    ("the domain user form is not used after the promotion", [("\"Administrator@$($Config.forest.name)\"", "'Administrator'")], ["signs in as the local administrator before the promotion"], "the domain account is a different logon"),
])
mutations("lab_vmstatus", [
    ("a paused guest is read as running", [("if ($clean -match 'VM status: paused') { return 'paused' }", "if ($clean -match 'VM status: paused') { return 'running' }")], ["reads the monitor answer"], "the watchdog would never reset a stopped guest"),
    ("an unknown answer is read as running", [("    return 'unreachable'\n}\n\nfunction Get-LabVmStatus", "    return 'running'\n}\n\nfunction Get-LabVmStatus")], ["reads the monitor answer"], "an answer nobody understands must not hide a dead QEMU"),
])


# ---------------------------------------------------------------------- the lab's Active Directory migration engine (lab/guest/AdMigration.Lib.ps1), tested against an in-memory directory
TARGETS["lab_migration"] = (LAB / "guest" / "AdMigration.Lib.ps1", [TESTS + "AdMigration.Tests.ps1"])
mutations("lab_migration", [
    # the YAML reader
    ("YAML: a tab is accepted", [('if ($raw -match "`t") { throw', 'if ($false) { throw')], ["refuses a tab"], "a tab makes the indentation mean something else"),
    ("YAML: an anchor is accepted", [("if ($value -match '^&|^\\*') { throw", "if ($false) { throw")], ["refuses an anchor"], "an alias would copy a value the reader never resolves"),
    ("YAML: a flow collection is accepted", [("if ($value -match '^[\\[{]') { throw", "if ($false) { throw")], ["refuses a flow collection"], "a list in brackets would be read as one text"),
    ("YAML: a block scalar is accepted", [("if ($value -match '^[|>]') { throw", "if ($false) { throw")], ["refuses a block scalar"], "the following lines would be dropped"),
    ("YAML: a top level key may repeat", [("if ($seenTop.ContainsKey($key)) { throw", "if ($false) { throw")], ["refuses a key twice"], "the second value would silently win"),
    ("YAML: an unknown key is ignored", [("else { throw \"line ${line}: the key '$key' is not part of the mapping", "else { continue; throw \"line ${line}: the key '$key' is not part of the mapping")], ["refuses a key the mapping does not use"], "a typo in a key name would drop that setting"),
    ("YAML: an unknown user key is ignored", [("if (-not $map.ContainsKey($userKey)) { throw", "if ($false) { throw")], ["refuses a user key the mapping does not use"], "a misspelt targetOu would send the user to the default OU"),
    ("YAML: a user key may repeat", [("if ($current[$map[$userKey]] -ne '') { throw", "if ($false) { throw")], ["refuses a user key twice"], "the second value would silently win"),
    ("YAML: removeSourceGroups may be any word", [("if ($flag -notin 'true', 'false') { throw", "if ($false) { throw")], ["refuses removeSourceGroups that is not true or false"], "maybe would read as false and keep the source groups"),
    ("YAML: a source group may repeat", [("if (@($groups | Where-Object { $_.Source -eq $groupSource }).Count -gt 0) { throw", "if ($false) { throw")], ["refuses a source group twice"], "two targets for one group is a contradiction"),
    ("YAML: the groups block is not read", [("$result.Groups = @($groups.ToArray())", "$result.Groups = @()")], ["reads the mapping the lab ships with"], "no group would be re-created"),
    # the mapping
    ("map: a source may repeat", [("if ($sources.ContainsKey([string]$u.Source)) {", "if ($false) {")], ["a source named twice"], "one account would be moved twice"),
    ("map: a target may repeat", [("if ($targets.ContainsKey([string]$u.Target)) {", "if ($false) {")], ["a target named twice"], "two accounts would fight for one name"),
    ("map: an account name need not be valid", [("if ([string]$u.$field -cnotmatch", "if ($false -and [string]$u.$field -cnotmatch")], ["a user with an invalid account name"], "the account name is the logon name"),
    ("map: a user may have no target OU", [("if (-not $ou) { $problems.Add", "if ($false) { $problems.Add")], ["a user with no target OU and no default"], "the move would have nowhere to go"),
    ("map: a principal name need not be name@domain", [("if ($u.TargetUpn -and [string]$u.TargetUpn -notmatch", "if ($false -and [string]$u.TargetUpn -notmatch")], ["a principal name that is not name@domain"], "Active Directory would refuse it at run time"),
    ("map: a mapping may list no users", [("if (@($Map.Users).Count -eq 0) {", "if ($false) {")], ["a mapping with no users"], "an empty mapping is a mistake, not a clean run"),
    ("map: the source OU need not be a path", [("if ([string]$Map.SourceOu -notmatch $ouPattern) {", "if ($false) {")], ["a source OU that is not a path"], "the account search would run against nothing"),
    ("map: a group may be mapped twice", [("if ($groupSources.ContainsKey([string]$g.Source)) {", "if ($false) {")], ["refuses a group mapped twice"], "one source group with two targets is ambiguous"),
    ("map: the file hash depends on line endings", [("$text = [System.IO.File]::ReadAllText($Path).Replace(\"`r`n\", \"`n\")", "$text = [System.IO.File]::ReadAllText($Path)")], ["does not change with its line endings"], "the hash must be the same on Windows and Linux"),
    ("map: an unknown file type is read as CSV", [("elseif ($Path -match '\\.csv$') {", "elseif ($true) {")], ["refuses a file that is not YAML or CSV"], "a text file is not a mapping"),
    # the seed
    ("seed: the version is not checked", [("if ($seed.version -ne 1) {", "if ($false) {")], ["a version other than 1"], "a seed of another shape must not be read as this one"),
    ("seed: an OU may come before its parent", [("if ($ou.path -and -not $ouPaths.ContainsKey([string]$ou.path)) { $problems.Add(\"The OU '$full' is listed before", "if ($false) { $problems.Add(\"The OU '$full' is listed before")], ["an OU listed before its parent"], "New-ADOrganizationalUnit needs the parent first"),
    ("seed: a group scope is not checked", [("if ($g.scope -notin 'Global', 'DomainLocal', 'Universal') { $problems.Add(\"Group '$($g.name)' has the scope", "if ($false) { $problems.Add(\"Group '$($g.name)' has the scope")], ["a group scope that does not exist"], "New-ADGroup would fail at run time"),
    ("seed: a user may sit in an OU that is not listed", [("if (-not $ouPaths.ContainsKey([string]$u.ou)) {", "if ($false) {")], ["a user in an OU that is not listed"], "New-ADUser would fail at run time"),
    ("seed: a user may be in a group nobody declared", [("foreach ($g in @($u.groups)) { if (-not $groupNames.ContainsKey([string]$g)) {", "foreach ($g in @($u.groups)) { if ($false) {")], ["a group that is not declared"], "the membership would fail at run time"),
    ("seed: a manager may be nobody", [("if ($u.managerSam -and -not $sams.ContainsKey([string]$u.managerSam)) {", "if ($false) {")], ["a manager that is not declared"], "the manager link would fail at run time"),
    ("seed: an account may be listed twice", [("if ($seenSam.ContainsKey([string]$u.sam)) {", "if ($false) {")], ["an account listed twice"], "the second row would silently be skipped"),
    ("seed: two accounts may share a display name in one OU", [("if ($seenName.ContainsKey($key)) {", "if ($false) {")], ["two accounts of one OU with one display name"], "the second New-ADUser would fail with a name clash that is not meant to be one"),
    # target names and groups
    ("name: the mapping's own principal name is ignored", [("if ($User.TargetUpn) { return [string]$User.TargetUpn }", "")], ["gives the mapping's own principal name"], "an explicit principal name is the point of the column"),
    ("name: the new principal name uses the old account name", [("return ('{0}@{1}' -f $User.Target, $suffix)", "return ('{0}@{1}' -f $User.Source, $suffix)")], ["gives the mapping's own principal name"], "the principal name must follow the new account name"),
    ("groups: the source group is kept when the mapping removes it", [("if (-not $Map.RemoveSourceGroups -and $out -notcontains $group) { $out.Add($group) }", "if ($out -notcontains $group) { $out.Add($group) }")], ["swaps each mapped group for its target"], "a retired group would keep its members"),
    ("groups: a group the mapping does not know is dropped", [("if ($hit.Count -eq 0) { if ($out -notcontains $group) { $out.Add($group) }; continue }", "if ($hit.Count -eq 0) { continue }")], ["swaps each mapped group for its target"], "access the mapping never mentioned would vanish"),
    # the dry run
    ("plan: a missing source is not a conflict", [("else { $status = 'Conflict'; $conflicts.Add(\"SourceMissing:", "else { $status = 'AlreadyMigrated'; $conflicts.Add(\"SourceMissing:")], ["a source account that does not exist"], "an account that is not there cannot be moved"),
    ("plan: a target in another OU counts as already migrated", [("if ($null -ne $already -and [string]$already.Ou -eq $targetOu) {", "if ($null -ne $already) {")], ["AlreadyMigrated, and a target in another OU as a conflict"], "an unrelated account with that name proves nothing"),
    ("plan: an account outside the source OU is planned", [("if ([string]$before.Ou -ne [string]$Map.SourceOu -and [string]$before.Ou -ne $targetOu) {", "if ($false) {")], ["a source account outside the source OU"], "the migration must not reach accounts outside its source OU"),
    ("plan: a missing target OU is not checked", [("if (-not (& $Directory.OuExists $targetOu)) {", "if ($false) {")], ["a target OU that does not exist"], "the move would fail half way"),
    ("plan: an account name clash is overwritten", [("if ($null -ne $holder) { $conflicts.Add(\"SamClash:", "if ($false) { $conflicts.Add(\"SamClash:")], ["names the three seeded conflicts", "lists seven moves and three conflicts"], "renaming onto a held name fails or takes over the other account"),
    ("plan: a principal name clash is overwritten", [("if ($null -ne $holder -and [string]$holder.Sam -ne [string]$u.Source) { $conflicts.Add(\"UpnClash:", "if ($false) { $conflicts.Add(\"UpnClash:")], ["a principal name another account already has"], "two accounts must not share a sign-in name"),
    ("plan: a name clash in the target OU is overwritten", [("if ($null -ne $holder -and [string]$holder.Sam -ne [string]$u.Source) { $conflicts.Add(\"NameClash:", "if ($false) { $conflicts.Add(\"NameClash:")], ["names the three seeded conflicts", "lists seven moves and three conflicts"], "an OU cannot hold two objects of one name"),
    ("plan: a missing target group is not a conflict", [("if (-not (& $Directory.GroupExists $targetGroup)) { $conflicts.Add(", "if ($false) { $conflicts.Add(")], ["names the three seeded conflicts", "lists seven moves and three conflicts"], "the membership could not be re-created"),
    ("plan: the source group is not taken out", [("if ($Map.RemoveSourceGroups) { $removes += $group }", "if ($false) { $removes += $group }")], ["plans the swapped groups"], "the legacy group could not be retired"),
    ("plan: a group already held is added again", [("if (@($before.Groups) -notcontains $targetGroup -and $adds -notcontains $targetGroup) { $adds += $targetGroup }", "if ($adds -notcontains $targetGroup) { $adds += $targetGroup }")], ["does not add an account to a target group it is already in"], "a membership that exists is not a change"),
    ("plan: an unmapped group is not mentioned", [("$notices.Add(\"GroupNotMapped: $group is not in the mapping and stays as it is\"); continue", "continue")], ["a group the mapping does not know stays as it is"], "the reader must be told what the migration leaves alone"),
    ("plan: a conflict is still Ready", [("if ($conflicts.Count -gt 0) { $status = 'Conflict' }", "if ($false) { $status = 'Conflict' }")], ["lists seven moves and three conflicts"], "a conflicting account would be moved"),
    ("plan: an account with nothing to change is a move", [("elseif ([string]$u.Target -eq [string]$u.Source -and [string]$before.Ou -eq $targetOu", "elseif ($false -and [string]$before.Ou -eq $targetOu")], ["nothing to change as AlreadyMigrated"], "a no-op row must not be journaled as a move"),
    ("plan: two rows may produce one name", [("if ($same.Count -gt 0) {", "if ($false) {")], ["two rows that would produce one principal name"], "the second row would clash with the first at run time"),
    # the apply
    ("apply: the move is skipped but recorded", [("{ & $Directory.MoveUser ([string]$row.Source) ([string]$row.TargetOu) }", "{ }")], ["moves the seven Ready accounts", "puts each moved account"], "the journal would say moved for an account still in the source OU"),
    ("apply: the rename is skipped but recorded", [("{ & $Directory.SetIdentity ([string]$row.Source) ([string]$row.Target) ([string]$row.TargetUpn) }", "{ }")], ["puts each moved account"], "the account would keep its old name"),
    ("apply: the target group membership is not re-created", [("{ & $Directory.AddMember $group ([string]$row.Target) }", "{ }")], ["re-creates the memberships in the target groups"], "the account would lose its access"),
    ("apply: the source group membership is not removed", [("{ & $Directory.RemoveMember $group ([string]$row.Target) }", "{ }")], ["re-creates the memberships in the target groups"], "the legacy group could not be retired"),
    ("apply: a conflict row is applied too", [("foreach ($row in @($Plan.Rows | Where-Object { $_.Status -eq 'Ready' })) {", "foreach ($row in @($Plan.Rows | Where-Object { $_.Status -ne 'AlreadyMigrated' })) {")], ["leaves the three conflicts exactly as they were"], "a conflict must never be forced"),
    ("apply: a failing step stops the whole run", [("catch {\n            $entry.State = 'Failed'", "catch {\n            throw\n            $entry.State = 'Failed'")], ["writes the journal before it makes the next change"], "one bad account must not stop the others"),
    ("apply: a failed account is journaled as Applied", [("$entry.State = 'Failed'", "$entry.State = 'Applied'")], ["writes the journal before it makes the next change"], "a failure must not be counted as a move"),
    ("apply: the journal is never saved", [("{ Save-LabMigrationJournal -Journal $journal -Path $JournalPath }\n    }\n    $moved =", "{ }\n    }\n    $moved =")], ["saves the journal after the run"], "an undo needs the record"),
    ("apply: an old entry for the same account is kept beside the new one", [("foreach ($old in $existing) { $null = $entries.Remove($old) }", "")], ["replaces its journal entry instead of adding a second one"], "the undo would act on the account twice"),
    ("apply: the manager is never re-pointed", [("if ($null -ne $now -and $wantManager -ne '' -and [string]$now.ManagerSam -ne $wantManager) {", "if ($false) {")], ["re-points the manager when the read-back differs"], "the account would lose its manager"),
    ("apply: the manager is re-pointed every time", [("[string]$now.ManagerSam -ne $wantManager) {", "$true) {")], ["keeps the manager link through the move and the rename"], "a write that changes nothing must not be journaled as a change"),
    ("apply: the expected groups are not swapped", [("Description = [string]$b.Description; Groups = @(Get-LabMigrationTargetGroup -Map $Map -Groups @($b.Groups))", "Description = [string]$b.Description; Groups = @($b.Groups)")], ["moves the seven Ready accounts", "re-creates the memberships"], "the read-back would be compared with the wrong groups"),
    ("apply: a manager moved by this run is not followed", [("$hit = @(@($Entry) | Where-Object { [string]$_.Source -eq $Sam -and $_.State -in 'Applied', 'Failed' -and $_.Renamed })", "$hit = @()")], ["keeps the manager link through the move and the rename"], "the manager would be looked for under its old name"),
    # the read-back report
    ("report: a missing account is called Verified", [("[pscustomobject]@{ Source = $entry.Source; Target = $entry.Target; Status = 'Missing';", "[pscustomobject]@{ Source = $entry.Source; Target = $entry.Target; Status = 'Verified';")], ["reports an account that vanished after the apply as Missing"], "an account that is not there is not migrated"),
    ("report: the OU is not compared", [("if ([string]$a.Ou -ne [string]$want.Ou) {", "if ($false) {")], ["does not count a move that did not happen", "names each kind of drift after the apply: OU"], "a move that did not happen must not count"),
    ("report: the principal name is not compared", [("if ([string]$a.Upn -ne [string]$want.Upn -and [string]$want.Upn -ne '') {", "if ($false) {")], ["names each kind of drift after the apply: principal name"], "a wrong sign-in name locks the person out"),
    ("report: the enabled flag is not compared", [("if ([bool]$a.Enabled -ne [bool]$want.Enabled) {", "if ($false) {")], ["names each kind of drift after the apply: enabled flag"], "an account enabled by a migration is a security finding"),
    ("report: the title is not compared", [("if ([string]$a.Title -ne [string]$want.Title) {", "if ($false) {")], ["names each kind of drift after the apply: title"], "attributes must survive the move"),
    ("report: the department is not compared", [("if ([string]$a.Department -ne [string]$want.Department) {", "if ($false) {")], ["names each kind of drift after the apply: department"], "attributes must survive the move"),
    ("report: the description is not compared", [("if ([string]$a.Description -ne [string]$want.Description) {", "if ($false) {")], ["names each kind of drift after the apply: description"], "attributes must survive the move"),
    ("report: the manager is not compared", [("if ([string]$a.ManagerSam -ne $wantManager) {", "if ($false) {")], ["names each kind of drift after the apply: manager", "does not count an account whose manager could not be re-pointed"], "a lost manager link is a finding"),
    ("report: the groups are not compared", [("if (($have -join ';') -ne ($need -join ';')) {", "if ($false) {")], ["does not count a membership that was not added", "does not count a membership that was not removed from the source group"], "access follows group membership"),
    ("report: a conflict is not counted", [("$conflict = @(@($PlanRow) | Where-Object { $_.Status -eq 'Conflict' }).Count", "$conflict = 0")], ["reports seven Verified, three Conflict"], "a skipped account makes the run incomplete"),
    ("report: a mismatch does not make the run Incomplete", [("if ($mismatch -eq 0 -and $missing -eq 0 -and $conflict -eq 0 -and $unproven -eq 0) { 'Complete' }", "if ($missing -eq 0 -and $conflict -eq 0 -and $unproven -eq 0) { 'Complete' }")], ["makes the run Incomplete when an account reads Mismatch"], "a wrong read-back must fail the run"),
    ("report: a missing account does not make the run Incomplete", [("if ($mismatch -eq 0 -and $missing -eq 0 -and $conflict -eq 0 -and $unproven -eq 0) { 'Complete' }", "if ($mismatch -eq 0 -and $conflict -eq 0 -and $unproven -eq 0) { 'Complete' }")], ["makes the run Incomplete when an account reads Missing"], "an account that is gone must fail the run"),
    ("report: an unproven AlreadyMigrated row is accepted", [("-and $conflict -eq 0 -and $unproven -eq 0) { 'Complete' }", "-and $conflict -eq 0) { 'Complete' }")], ["keeps the run Incomplete while a row the plan calls AlreadyMigrated"], "an unrelated account with the target name would pass as a migration"),
    ("journal: a journal of another version is read", [("if ($journal.Version -ne 1) { throw", "if ($false) { throw")], ["refuses a journal written by another version"], "an undo of another shape would act on the wrong fields"),
    # the undo
    ("undo: an account moved since is moved back too", [("if ([string]$now.Ou -ne $expectedOu) {", "if ($false) {")], ["leaves an account alone that somebody moved after the migration"], "only what the migration moved may be returned"),
    ("undo: the removed memberships are not put back", [("if (& $Directory.GroupExists $group) { & $Directory.AddMember $group $name }", "if (& $Directory.GroupExists $group) { }")], ["puts every account the migration moved back as it was"], "the account would stay out of its old groups"),
    ("undo: the added memberships are not taken out", [("if (@($b.Groups) -notcontains $group) { & $Directory.RemoveMember $group $name }", "if (@($b.Groups) -notcontains $group) { }")], ["puts every account the migration moved back as it was"], "the account would keep access the migration gave it"),
    ("undo: the manager is not put back", [("if ($entry.ManagerRepointed) { & $Directory.SetManager", "if ($false) { & $Directory.SetManager")], ["puts a manager link back that the migration re-pointed"], "the manager the migration changed would stay changed"),
    ("undo: the old name is not restored", [("if ($entry.Renamed) { & $Directory.SetIdentity $name ([string]$b.Sam) ([string]$b.Upn); $name = [string]$b.Sam }", "if ($entry.Renamed) { $name = [string]$b.Sam }")], ["puts every account the migration moved back as it was"], "the account would keep its new name"),
    ("undo: the account is not moved back", [("if ($entry.Moved) { & $Directory.MoveUser $name ([string]$b.Ou) }", "")], ["puts every account the migration moved back as it was"], "the account would stay in the target OU"),
    ("undo: a restore is counted without a read-back", [("if ($problems.Count -eq 0) { $entry.State = 'Undone';", "if ($true) { $entry.State = 'Undone';")], ["does not count a restore it could not read back"], "an undo that changed nothing must not be counted"),
    ("undo: the old groups are not read back", [("foreach ($group in @($b.Groups)) { if (@($back.Groups) -notcontains $group) { $problems.Add(\"not back in $group\") } }", "")], ["does not count a membership that was not put back"], "a missing membership must fail the undo"),
    ("undo: the added groups are not read back", [("foreach ($group in @($entry.GroupsAdded)) { if (@($b.Groups) -notcontains $group -and @($back.Groups) -contains $group) { $problems.Add(\"still in $group\") } }", "")], ["does not count a group the migration added that is still there"], "a leftover membership must fail the undo"),
    ("undo: a second undo acts on entries again", [("if ($entry.State -notin 'Applied', 'Failed') { continue }", "")], ["a second undo changes nothing"], "an undone account must not be undone twice"),
])

# ---------------------------------------------------------------------- incident response: ransomware triage and inbox rules
TARGETS.update({
    "ransomware": (MOD / "Public" / "Invoke-MspRansomwareTriage.ps1", [TESTS + "Incident.Tests.ps1"]),
    "inbox_private": (MOD / "Private" / "InboxRules.ps1", [TESTS + "Incident.Tests.ps1"]),
    "inbox_enable": (MOD / "Public" / "Set-MspInboxRuleEnabled.ps1", [TESTS + "Incident.Tests.ps1"]),
    "inbox_finding": (MOD / "Public" / "Get-MspInboxRuleFinding.ps1", [TESTS + "Incident.Tests.ps1"]),
})
mutations("ransomware", [
    ("triage: the entropy threshold is zero", [("$threshold = if ($isText) { 7.0 } else { 7.2 }", "$threshold = if ($isText) { 0.0 } else { 0.0 }")], ["flags nothing in a clean tree", "renamed encrypted file"], "a clean tree of real documents must not be flagged"),
    ("triage: the signature is never trusted", [("$signatureOk = (-not $isText) -and", "$signatureOk = $false -and")], ["flags nothing in a clean tree", "agrees with a count made in the test"], "a real docx, pdf, jpg or png is high entropy too and must pass on its signature"),
    ("triage: five encrypted files are not enough for Likely", [("$encrypted -ge 5 -or", "$encrypted -ge 50 -or")], ["agrees with a count made in the test"], "the verdict threshold is what separates Likely from Possible"),
    ("triage: a tiny file is judged on content", [("if ($entry.Length -lt 512) { $tooSmall++ }", "if ($entry.Length -lt 1) { $tooSmall++ }")], ["counts a file under 512 bytes as too small"], "a file with no usable entropy must not be flagged"),
    ("triage: a note is accepted without its words", [("if ($hits -ge 2)", "if ($hits -ge 0)")], ["does not call a note-named text file a note"], "a readme.txt is not a ransom note"),
    ("triage: the burst window is far too wide", [(".TotalMinutes -gt 10)", ".TotalMinutes -gt 100000)")], ["reports the busiest 10 minute burst"], "the burst is the busiest ten minutes, not the whole tree"),
    ("triage: the restore point is the last flagged write", [("$restorePoint = $times[0]", "$restorePoint = $times[-1]")], ["reports the busiest 10 minute burst"], "restore from before the FIRST flagged write"),
    ("triage: two known extensions count as a double extension", [("($known -contains $innerExt) -and $ext -and ($known -notcontains $ext)", "($known -contains $innerExt) -and $ext")], ["does not call a known extension followed by another known one"], "report.tar.gz style names are not ransomware"),
])
mutations("inbox_private", [
    ("inbox: a forward to the own domain is outside", [("if ($internal -notcontains $domain)", "if ($internal -contains $domain)")], ["gives each kind of rule the risk the table says", "names the outside address"], "only an outside address is a High forward"),
    ("inbox: RSS Subscriptions is not a hidden folder", [("'rss feeds', 'rss subscriptions', ", "'rss feeds', ")], ["gives each kind of rule the risk the table says"], "attackers hide mail in RSS Subscriptions"),
    ("inbox: delete with no condition is not High", [("if (-not $hasCondition) { $reasons.Add('delete-all-mail'); $high = $true }", "if ($false) { $reasons.Add('delete-all-mail'); $high = $true }")], ["gives each kind of rule the risk the table says"], "a rule that deletes everything is High"),
    ("inbox: the invoice and payment words are dropped", [("'invoice', 'payment', ", "")], ["gives each kind of rule the risk the table says", "agrees with the table"], "business email compromise hides invoice and payment mail"),
    ("inbox: mark as read on sensitive words is not rated", [("if ($sensitive) { $reasons.Add('mark-read-sensitive-words')", "if ($false) { $reasons.Add('mark-read-sensitive-words')")], ["gives each kind of rule the risk the table says"], "marking security mail as read is a Medium finding"),
])
mutations("inbox_enable", [
    ("inbox switch: a rule already in the wanted state is written", [("if ($before -eq $Enabled) {", "if ($false) {")], ["says NoChange without writing"], "no write when nothing changes"),
    ("inbox switch: a refused write is called Complete", [("'Complete' } else { 'Mismatch' }", "'Complete' } else { 'Complete' }")], ["does not call a write Complete when the fresh read"], "Complete means the fresh read shows the wanted state"),
    ("inbox switch: the body always says true", [("[ordered]@{ isEnabled = $Enabled }", "[ordered]@{ isEnabled = $true }")], ["switches a rule off, reads it back"], "the write must carry the wanted value"),
])
mutations("inbox_finding", [
    ("inbox audit: a Medium rule is not a Review", [("elseif (@($judged | Where-Object Risk -EQ 'Medium').Count -gt 0) { 'Review' }", "elseif ($false) { 'Review' }")], ["says Clear for a mailbox with only harmless rules and Review"], "the verdict must follow the worst rule"),
])


# ---------------------------------------------------------------------- runner
def pwsh() -> str:
    for candidate in (os.environ.get("MSP_PWSH"), shutil.which("pwsh")):
        if candidate:
            return candidate
    fallback = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "pwsh.exe"
    if fallback.exists():
        return str(fallback)
    raise SystemExit("pwsh (PowerShell 7) was not found; set MSP_PWSH")


def suites_of(target: str, only: list[str] | None = None) -> list[str]:
    return [s for s in (only or TARGETS[target][1]) if (ROOT / s).exists()]


def run_suite(target: str, timeout: int = MUTANT_TIMEOUT_SECONDS, only: list[str] | None = None, stop_at_first_red: bool = False):
    """Returns (all_green, failed test names), or (None, []) when the run hung. The Pester files run one after another; `only` narrows them to the files a guard belongs to, and
    `stop_at_first_red` leaves the rest alone once one file has failed (a guard is killed when the test it names fails, and the later files cannot change that)."""
    failed: list[str] = []
    for suite in suites_of(target, only):
        cmd = [pwsh(), "-NoProfile", "-File", str(ROOT / TESTS / "Invoke-Tests.ps1"), "-Path", str(ROOT / suite)]
        try:
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            return None, []
        failed += [line[len("FAILED "):] for line in r.stdout.splitlines() if line.startswith("FAILED ")]
        if r.returncode != 0 and not failed:
            failed.append("(the test run itself failed: exit %d)" % r.returncode)
        if failed and stop_at_first_red:
            break
    return not failed, failed


def missing_targets(only: str | None = None) -> list[str]:
    """Guards whose old text is gone from its file, or that change nothing. Such a guard proves nothing."""
    texts: dict[str, str] = {}
    problems = []
    for target, name, edits, *_ in MUTATIONS:
        if only and target != only:
            continue
        path = TARGETS[target][0]
        if target not in texts:
            if not path.exists():
                problems.append(f"{name}: {path.name} does not exist")
                continue
            texts[target] = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        for old, new in edits:
            if texts[target].count(old) != 1:
                problems.append(f"{name}: its target text appears {texts[target].count(old)} times in {path.name}, it must appear once")
            elif old == new:
                problems.append(f"{name}: the mutation changes nothing")
    return problems


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("--check-targets", action="store_true", help="only check that every guard finds its target text, edit nothing")
    parser.add_argument("--match", help="comma separated words; only guards whose name holds one run")
    parser.add_argument("--only", choices=sorted(TARGETS), help="only the guards of one target")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    problems = missing_targets(args.only)
    if problems:
        print("update this file before mutating:\n  " + "\n  ".join(problems))
        return 1
    chosen = [m for m in MUTATIONS if not args.only or m[0] == args.only]
    if args.check_targets:
        print(f"all {len(chosen)} guards find their target")
        return 0

    match = args.match.split(",") if args.match else None
    used = sorted({m[0] for m in chosen})
    originals = {t: TARGETS[t][0].read_bytes() for t in used}

    def _terminate(signum, frame):
        raise SystemExit(128 + signum)

    try:
        signal.signal(signal.SIGTERM, _terminate)
    except ValueError:
        pass

    killed = survived = wrong_test = skipped = 0
    try:
        every_suite = sorted({suite for target in used for suite in suites_of(target)})
        for suite in every_suite:          # each Pester file once, however many targets share it
            green, failed = run_suite(used[0], BASELINE_TIMEOUT_SECONDS, only=[suite])
            if green is not True:
                print(f"baseline suite {suite} is RED or hung, fix that before mutating: {failed[:3]}")
                return 1
        print("baseline: green (%d Pester files)" % len(every_suite))
        ran = 0
        for target, name, edits, expected, why, flags, suites in chosen:
            if match and not any(word in name for word in match):
                continue
            if flags == LINUX_ONLY and os.name == "nt":
                print(f"[skip] {name}: guarded by a test that is skipped on Windows; the Linux job runs it")
                skipped += 1
                continue
            ran += 1
            path = TARGETS[target][0]
            original = originals[target]
            crlf = b"\r\n" in original
            text = original.decode("utf-8").replace("\r\n", "\n")
            mutated = text
            for old, new in edits:
                mutated = mutated.replace(old, new, 1)
            assert mutated != text, f"{name}: the mutation changed nothing, so a green result would mean nothing"
            if crlf:
                mutated = mutated.replace("\n", "\r\n")
            try:
                path.write_bytes(mutated.encode("utf-8"))
                green, failed = run_suite(target, only=suites, stop_at_first_red=True)
            finally:
                path.write_bytes(original)
            if green is None:
                print(f"[ok]   {name}: suite HUNG, so the guard also stops an endless loop")
                killed += 1
            elif green:
                print(f"[FAIL] {name}: suite stayed GREEN, so nothing tests that {why}")
                survived += 1
            elif any(frag in test for test in failed for frag in expected):
                print(f"[ok]   {name}: failed {len(failed)} test(s), including the expected one")
                killed += 1
            else:
                print(f"[FAIL] {name}: the suite went red but not in {expected}; failed: {failed[:4]}")
                wrong_test += 1

        print()
        for suite in every_suite:
            green, _ = run_suite(used[0], BASELINE_TIMEOUT_SECONDS, only=[suite])
            if green is not True:
                print("suite is RED or hung after restoring, a mutation leaked")
                return 1
        print("source restored, suites green again")
        print(f"mutants run {ran}: killed {killed}, survived {survived}, killed by the wrong test {wrong_test}, skipped on this platform {skipped}")
        bad = survived + wrong_test
        print(f"mutation control: {'PASS' if bad == 0 else str(bad) + ' UNTESTED GUARD(S)'}")
        return 1 if bad else 0
    finally:
        for target, original in originals.items():
            path = TARGETS[target][0]
            if path.read_bytes() != original:
                path.write_bytes(original)


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
