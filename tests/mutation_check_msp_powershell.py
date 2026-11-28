# LIFESPAN: permanent (the repo's own mutation check for the MspAutomation PowerShell module, run by hand and in CI)
"""Mutation control for msp-powershell/: break each guard of the PowerShell module one at a time and prove the Pester tests notice.

It follows tests/mutation_check_msp.py. Each mutant names the test that must be among the failures, so a guard cannot be "covered" by an unrelated test that happens to break.
Only the Pester files that guard a target run for it. Needs PowerShell 7 (`pwsh`) with Pester 5 and python on the path; the stand-in servers are started by the tests themselves.

THIS EDITS THE SOURCE FILES IN PLACE. It writes each mutation into the real file, runs the tests, and writes the original bytes back. Run it in a COPY of the repository, never in a tree
a sync might commit: a killed process can leave a weakened guard in the source, and `git diff` is how to check. A normal exit, Ctrl-C and SIGTERM all restore the files first.

A mutant marked LINUX_ONLY is guarded by a test that is skipped on Windows (the platform check of the real executor). On Windows it is reported as skipped, not as killed; the Linux CI job runs it.

    python tests/mutation_check_msp_powershell.py --check-targets      only confirm every guard finds its text exactly once
    python tests/mutation_check_msp_powershell.py --only triage        one target (common, ninjaone, connectwise, remediation, triage, windows, rules)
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

# (target, name, [(old, new), ...], test-name fragments of which at least one must be among the failures, why, flags)
MUTATIONS: list[tuple] = []


def mutations(target: str, rows: list[tuple]) -> None:
    for row in rows:
        name, edits, expected, why = row[:4]
        MUTATIONS.append((target, name, edits, expected, why, row[4] if len(row) > 4 else ""))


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
     ["follows forward-only paging"], "an object where a list belongs is a changed answer"),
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


# ---------------------------------------------------------------------- runner
def pwsh() -> str:
    for candidate in (os.environ.get("MSP_PWSH"), shutil.which("pwsh")):
        if candidate:
            return candidate
    fallback = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "pwsh.exe"
    if fallback.exists():
        return str(fallback)
    raise SystemExit("pwsh (PowerShell 7) was not found; set MSP_PWSH")


def suites_of(target: str) -> list[str]:
    return [s for s in TARGETS[target][1] if (ROOT / s).exists()]


def run_suite(target: str, timeout: int = MUTANT_TIMEOUT_SECONDS):
    """Returns (all_green, failed test names), or (None, []) when the run hung. The Pester files run one after another."""
    failed: list[str] = []
    for suite in suites_of(target):
        cmd = [pwsh(), "-NoProfile", "-File", str(ROOT / TESTS / "Invoke-Tests.ps1"), "-Path", str(ROOT / suite)]
        try:
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            return None, []
        failed += [line[len("FAILED "):] for line in r.stdout.splitlines() if line.startswith("FAILED ")]
        if r.returncode != 0 and not failed:
            failed.append("(the test run itself failed: exit %d)" % r.returncode)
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
        for target in used:
            green, failed = run_suite(target, BASELINE_TIMEOUT_SECONDS)
            if green is not True:
                print(f"baseline suite for {TARGETS[target][0].name} is RED or hung, fix that before mutating: {failed[:3]}")
                return 1
        print("baseline: green")
        ran = 0
        for target, name, edits, expected, why, flags in chosen:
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
                green, failed = run_suite(target)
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
        for target in used:
            green, _ = run_suite(target, BASELINE_TIMEOUT_SECONDS)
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
    sys.exit(main())
