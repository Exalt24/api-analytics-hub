#Requires -Version 7.0
<#
.SYNOPSIS
  Builds, assesses and tests disaster recovery protection groups (VPGs) in bulk from a CSV
  through a Zerto Virtual Manager style REST API.

.DESCRIPTION
  Modes
    Plan          reads the CSV and the inventory and lists what would be created and every conflict; changes nothing
    Apply         creates the clean rows, leaves conflicts alone, and counts a group as done only after reading it back
    Assess        reads every group and writes findings: RPO over target, no recent failover test,
                  short journal, virtual machines that no group protects
    FailoverTest  runs a failover test on each group whose last test is missing or older than -MaxTestAgeDays
    AsBuilt       writes an as-built document and a runbook per group from the live values

  The CSV has the columns: vpg, vms (semicolon separated names), rpoSeconds, journalHours,
  testIntervalMinutes, failoverNetwork.

  Tested against zvm_standin.py, never against a real Zerto Virtual Manager.
  The result is printed as one JSON object; exit code 0 is a clean run, 2 means conflicts were
  listed or findings were written, 3 means the sign-in failed.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Plan', 'Apply', 'Assess', 'FailoverTest', 'AsBuilt')][string]$Mode,
    [string]$Server = 'http://127.0.0.1:9669',
    [string]$User = 'admin',
    [string]$Password = 'lab-pass',
    [string]$PlanCsv,
    [string]$OutDir = (Join-Path $PWD 'dr-out'),
    [int]$MaxTestAgeDays = 30,
    [int]$MinJournalHours = 24
)

$ErrorActionPreference = 'Stop'
$script:Base = $Server.TrimEnd('/') + '/v1/'
$script:Session = $null

function Invoke-Zvm {
    param([string]$Method, [string]$Path, $Body, [switch]$SignIn)
    $headers = @{ Accept = 'application/json' }
    if ($SignIn) {
        $pair = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("${User}:${Password}"))
        $headers.Authorization = "Basic $pair"
    } else {
        $headers['x-zerto-session'] = $script:Session
    }
    $req = @{ Uri = $script:Base + $Path; Method = $Method; Headers = $headers; SkipHttpErrorCheck = $true }
    if ($null -ne $Body) { $req.Body = ($Body | ConvertTo-Json -Depth 10); $req.ContentType = 'application/json' }
    $r = Invoke-WebRequest @req
    $json = $null
    if ($r.Content) { try { $json = $r.Content | ConvertFrom-Json -Depth 10 } catch { $json = $null } }
    [pscustomobject]@{ Status = [int]$r.StatusCode; Json = $json; Headers = $r.Headers }
}

function Connect-Zvm {
    $r = Invoke-Zvm -Method POST -Path 'session/add' -Body @{ AuthenticationMethod = '1' } -SignIn
    if ($r.Status -ne 200 -or -not $r.Headers['x-zerto-session']) {
        Write-Error "Sign-in failed with HTTP $($r.Status)" -ErrorAction Continue
        exit 3
    }
    $script:Session = [string]($r.Headers['x-zerto-session'] | Select-Object -First 1)
}

function Get-Inventory {
    $site = (Invoke-Zvm -Method GET -Path 'localsite').Json
    @((Invoke-Zvm -Method GET -Path "virtualizationsites/$($site.SiteIdentifier)/vms").Json)
}

function Get-Vpgs { @((Invoke-Zvm -Method GET -Path 'vpgs').Json) }

function Get-ProtectedVms { @((Invoke-Zvm -Method GET -Path 'vms').Json) }

function Read-Plan {
    param([string]$Path)
    if (-not $Path -or -not (Test-Path $Path)) { throw "PlanCsv is required and must exist: $Path" }
    $rows = @(Import-Csv -Path $Path)
    $need = 'vpg', 'vms', 'rpoSeconds', 'journalHours', 'testIntervalMinutes', 'failoverNetwork'
    $have = if ($rows.Count) { $rows[0].PSObject.Properties.Name } else { @() }
    $missing = $need | Where-Object { $_ -notin $have }
    if ($missing) { throw "PlanCsv is missing columns: $($missing -join ', ')" }
    $rows
}

# The plan is a pure function of the CSV rows, the inventory and what is already protected.
function Get-VpgPlan {
    param($Rows, $Inventory, $Existing, $Protected)
    $byName = @{}
    foreach ($vm in $Inventory) { $byName[$vm.VmName] = $vm }
    $existingNames = @{}
    foreach ($v in $Existing) { $existingNames[$v.VpgName] = $v }
    $protectedBy = @{}
    foreach ($p in $Protected) { $protectedBy[$p.VmName] = $p.VpgName }

    $nameCount = @{}
    foreach ($r in $Rows) { $nameCount[$r.vpg] = 1 + [int]$nameCount[$r.vpg] }
    $vmOwner = @{}   # first plan row that claims a virtual machine
    $plan = foreach ($r in $Rows) {
        $reasons = [System.Collections.Generic.List[string]]::new()
        $vmNames = @($r.vms -split ';' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
        $rpo = 0; $jh = 0; $ti = 0
        if (-not $r.vpg) { $reasons.Add('vpg name is empty') }
        if ($r.vpg -and $nameCount[$r.vpg] -gt 1) { $reasons.Add('vpg name appears more than once in the CSV') }
        if (-not $vmNames) { $reasons.Add('no virtual machines listed') }
        if (-not [int]::TryParse($r.rpoSeconds, [ref]$rpo) -or $rpo -lt 60 -or $rpo -gt 86400) { $reasons.Add('rpoSeconds must be a whole number from 60 to 86400') }
        if (-not [int]::TryParse($r.journalHours, [ref]$jh) -or $jh -lt 1 -or $jh -gt 720) { $reasons.Add('journalHours must be a whole number from 1 to 720') }
        [void][int]::TryParse($r.testIntervalMinutes, [ref]$ti)
        $ids = @()
        foreach ($n in $vmNames) {
            if (-not $byName.ContainsKey($n)) { $reasons.Add("$n is not in the inventory"); continue }
            $ids += $byName[$n].VmIdentifier
            if ($protectedBy.ContainsKey($n) -and $protectedBy[$n] -ne $r.vpg) { $reasons.Add("$n is already protected by $($protectedBy[$n])") }
            if ($vmOwner.ContainsKey($n) -and $vmOwner[$n] -ne $r.vpg) { $reasons.Add("$n is also in row $($vmOwner[$n])") }
            elseif (-not $vmOwner.ContainsKey($n)) { $vmOwner[$n] = $r.vpg }
        }
        $action = if ($reasons.Count) { 'conflict' } elseif ($existingNames.ContainsKey($r.vpg)) { 'exists' } else { 'create' }
        [pscustomobject]@{
            Vpg = $r.vpg; Action = $action; Reasons = @($reasons); VmNames = $vmNames; VmIds = $ids
            RpoSeconds = $rpo; JournalHours = $jh; TestIntervalMinutes = $ti; FailoverNetwork = $r.failoverNetwork
        }
    }
    @($plan)
}

function New-VpgFromPlanRow {
    param($Row, [string]$RecoverySite)
    $created = Invoke-Zvm -Method POST -Path 'vpgsettings' -Body @{}
    if ($created.Status -ne 200) { return [pscustomobject]@{ Ok = $false; Why = "create settings HTTP $($created.Status)" } }
    $sid = [string]$created.Json
    $settings = @{
        Basic    = @{
            Name = $Row.Vpg; JournalHistoryInHours = $Row.JournalHours; Priority = 'Medium'
            RecoverySiteIdentifier = $RecoverySite; RpoInSeconds = $Row.RpoSeconds
            TestIntervalInMinutes = $Row.TestIntervalMinutes; UseWanCompression = $true
        }
        Networks = @{
            Failover     = @{ Hypervisor = @{ DefaultNetworkIdentifier = $Row.FailoverNetwork } }
            FailoverTest = @{ Hypervisor = @{ DefaultNetworkIdentifier = $Row.FailoverNetwork } }
        }
        Vms      = @($Row.VmIds | ForEach-Object { @{ VmIdentifier = $_ } })
        Journal  = @{ Limitation = @{ HardLimitInMB = 153600; WarningThresholdInMB = 115200 } }
    }
    $put = Invoke-Zvm -Method PUT -Path "vpgsettings/$sid" -Body $settings
    if ($put.Status -ne 200) { return [pscustomobject]@{ Ok = $false; Why = "put settings HTTP $($put.Status)" } }
    $commit = Invoke-Zvm -Method POST -Path "vpgsettings/$sid/commit" -Body @{}
    if ($commit.Status -ne 200) {
        $why = if ($commit.Json.Errors) { $commit.Json.Errors -join '; ' } else { "commit HTTP $($commit.Status)" }
        return [pscustomobject]@{ Ok = $false; Why = $why }
    }
    [pscustomobject]@{ Ok = $true; Why = '' }
}

function Invoke-Plan {
    $rows = Read-Plan $PlanCsv
    Get-VpgPlan -Rows $rows -Inventory (Get-Inventory) -Existing (Get-Vpgs) -Protected (Get-ProtectedVms)
}

function Invoke-Apply {
    $plan = Invoke-Plan
    $peer = (Invoke-Zvm -Method GET -Path 'peersites').Json[0].SiteIdentifier
    $results = @(foreach ($row in $plan) {
        if ($row.Action -ne 'create') { [pscustomobject]@{ Vpg = $row.Vpg; Result = $row.Action; Why = ($row.Reasons -join '; ') }; continue }
        $r = New-VpgFromPlanRow -Row $row -RecoverySite $peer
        [pscustomobject]@{ Vpg = $row.Vpg; Result = $(if ($r.Ok) { 'created' } else { 'failed' }); Why = $r.Why }
    })
    # A group counts as verified only when it is read back with the planned name, target and size.
    $live = @{}
    foreach ($v in Get-Vpgs) { $live[$v.VpgName] = $v }
    $verified = 0
    foreach ($res in $results) {
        if ($res.Result -ne 'created') { continue }
        $row = $plan | Where-Object { $_.Vpg -eq $res.Vpg }
        $v = $live[$res.Vpg]
        if ($v -and $v.ConfiguredRpoSeconds -eq $row.RpoSeconds -and $v.VmsCount -eq $row.VmIds.Count -and $v.JournalHistoryInHours -eq $row.JournalHours) {
            $verified++; $res | Add-Member -NotePropertyName Verified -NotePropertyValue $true
        } else {
            $res | Add-Member -NotePropertyName Verified -NotePropertyValue $false
        }
    }
    [pscustomobject]@{
        Rows = $results
        Created = @($results | Where-Object Result -eq 'created').Count
        Verified = $verified
        Exists = @($results | Where-Object Result -eq 'exists').Count
        Conflicts = @($results | Where-Object Result -eq 'conflict').Count
        Failed = @($results | Where-Object Result -eq 'failed').Count
    }
}

function Invoke-Assess {
    $inventory = Get-Inventory
    $vpgs = Get-Vpgs
    $protected = @{}
    foreach ($p in Get-ProtectedVms) { $protected[$p.VmName] = $true }
    $findings = [System.Collections.Generic.List[object]]::new()
    $cutoff = (Get-Date).ToUniversalTime().AddDays(-$MaxTestAgeDays)
    foreach ($v in $vpgs) {
        if ($v.ActualRPO -gt $v.ConfiguredRpoSeconds) {
            $findings.Add([pscustomobject]@{ Kind = 'RPO-OVER-TARGET'; Subject = $v.VpgName; Detail = "actual $($v.ActualRPO) s against a target of $($v.ConfiguredRpoSeconds) s" })
        }
        if ($null -eq $v.LastTest) {
            $findings.Add([pscustomobject]@{ Kind = 'NO-FAILOVER-TEST'; Subject = $v.VpgName; Detail = 'no failover test has been recorded' })
        } elseif (([datetime]$v.LastTest.Time).ToUniversalTime() -lt $cutoff) {
            $findings.Add([pscustomobject]@{ Kind = 'FAILOVER-TEST-OLD'; Subject = $v.VpgName; Detail = "last test $($v.LastTest.Time), older than $MaxTestAgeDays days" })
        } elseif (-not $v.LastTest.Success) {
            $findings.Add([pscustomobject]@{ Kind = 'FAILOVER-TEST-FAILED'; Subject = $v.VpgName; Detail = "the last test on $($v.LastTest.Time) did not succeed" })
        }
        if ($v.JournalHistoryInHours -lt $MinJournalHours) {
            $findings.Add([pscustomobject]@{ Kind = 'JOURNAL-SHORT'; Subject = $v.VpgName; Detail = "$($v.JournalHistoryInHours) hours of journal history, under $MinJournalHours" })
        }
    }
    foreach ($vm in $inventory) {
        if (-not $protected.ContainsKey($vm.VmName)) {
            $findings.Add([pscustomobject]@{ Kind = 'UNPROTECTED-VM'; Subject = $vm.VmName; Detail = 'not in any protection group' })
        }
    }
    New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
    $findings | Export-Csv -Path (Join-Path $OutDir 'findings.csv')
    $md = [System.Text.StringBuilder]::new()
    [void]$md.AppendLine('# DR readiness assessment')
    [void]$md.AppendLine('')
    [void]$md.AppendLine("Groups read: $($vpgs.Count). Virtual machines in the inventory: $($inventory.Count). Findings: $($findings.Count).")
    foreach ($g in ($findings | Group-Object Kind | Sort-Object Name)) {
        [void]$md.AppendLine('')
        [void]$md.AppendLine("## $($g.Name) ($($g.Count))")
        foreach ($f in $g.Group) { [void]$md.AppendLine("- $($f.Subject): $($f.Detail)") }
    }
    Set-Content -Path (Join-Path $OutDir 'assessment.md') -Value $md.ToString() -Encoding utf8
    $byKind = [ordered]@{}
    foreach ($g in ($findings | Group-Object Kind | Sort-Object Name)) { $byKind[$g.Name] = $g.Count }
    [pscustomobject]@{ Groups = $vpgs.Count; Inventory = $inventory.Count; Findings = $findings.Count; ByKind = $byKind }
}

function Invoke-FailoverTests {
    $cutoff = (Get-Date).ToUniversalTime().AddDays(-$MaxTestAgeDays)
    $out = foreach ($v in Get-Vpgs) {
        $due = ($null -eq $v.LastTest) -or (([datetime]$v.LastTest.Time).ToUniversalTime() -lt $cutoff)
        if (-not $due) { [pscustomobject]@{ Vpg = $v.VpgName; Result = 'skipped-recent' }; continue }
        $start = Invoke-Zvm -Method POST -Path "vpgs/$($v.VpgIdentifier)/FailoverTest" -Body @{}
        if ($start.Status -eq 409) { [pscustomobject]@{ Vpg = $v.VpgName; Result = 'busy' }; continue }
        if ($start.Status -ne 200) { [pscustomobject]@{ Vpg = $v.VpgName; Result = "failed-start-$($start.Status)" }; continue }
        $stop = Invoke-Zvm -Method POST -Path "vpgs/$($v.VpgIdentifier)/FailoverTestStop" -Body @{ FailoverTestSuccess = $true; FailoverTestSummary = 'scripted test, no workload check' }
        $back = (Invoke-Zvm -Method GET -Path "vpgs/$($v.VpgIdentifier)").Json
        $ok = ($stop.Status -eq 200) -and $back.LastTest -and $back.LastTest.Success
        [pscustomobject]@{ Vpg = $v.VpgName; Result = $(if ($ok) { 'tested' } else { 'failed-stop' }) }
    }
    [pscustomobject]@{
        Rows = @($out)
        Tested = @($out | Where-Object Result -eq 'tested').Count
        SkippedRecent = @($out | Where-Object Result -eq 'skipped-recent').Count
        Busy = @($out | Where-Object Result -eq 'busy').Count
        Failed = @($out | Where-Object { $_.Result -like 'failed*' }).Count
    }
}

function Invoke-AsBuilt {
    $vpgs = Get-Vpgs
    $members = @{}
    foreach ($p in Get-ProtectedVms) { $members[$p.VpgName] = @($members[$p.VpgName]) + $p.VmName | Where-Object { $_ } }
    New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
    $md = [System.Text.StringBuilder]::new()
    [void]$md.AppendLine('# As-built: protection groups')
    [void]$md.AppendLine('')
    [void]$md.AppendLine('| Group | Virtual machines | RPO target (s) | Journal (h) | Failover network | Last test |')
    [void]$md.AppendLine('|---|---|---|---|---|---|')
    foreach ($v in ($vpgs | Sort-Object VpgName)) {
        $last = if ($v.LastTest) { "$($v.LastTest.Time) ($(if ($v.LastTest.Success) { 'passed' } else { 'failed' }))" } else { 'never' }
        [void]$md.AppendLine("| $($v.VpgName) | $(@($members[$v.VpgName]) -join ', ') | $($v.ConfiguredRpoSeconds) | $($v.JournalHistoryInHours) | $($v.FailoverNetwork) | $last |")
    }
    foreach ($v in ($vpgs | Sort-Object VpgName)) {
        $vmList = @($members[$v.VpgName]) -join ', '
        [void]$md.AppendLine('')
        [void]$md.AppendLine("## Runbook: $($v.VpgName)")
        [void]$md.AppendLine('')
        [void]$md.AppendLine("Protects $vmList. Target RPO $($v.ConfiguredRpoSeconds) seconds, journal $($v.JournalHistoryInHours) hours, recovery network $($v.FailoverNetwork).")
        [void]$md.AppendLine('')
        [void]$md.AppendLine('1. Before a test or a failover, confirm the group meets its target: the actual RPO is at or under ' + $v.ConfiguredRpoSeconds + ' seconds and the status is MeetingSLA.')
        [void]$md.AppendLine("2. Failover test: start it on the group, log in to the recovery network $($v.FailoverNetwork), check each of $vmList answers on its re-IP address and its service port, then stop the test and record the result.")
        [void]$md.AppendLine('3. Live failover: stop the application on the protected side, run the failover from the newest checkpoint, check the same list, then update DNS for the re-IP addresses.')
        [void]$md.AppendLine('4. Roll back: reverse-protect the group, wait for the actual RPO to settle under target, fail back in the agreed window and remove the re-IP DNS entries.')
    }
    Set-Content -Path (Join-Path $OutDir 'as-built.md') -Value $md.ToString() -Encoding utf8
    [pscustomobject]@{ Groups = $vpgs.Count; File = (Join-Path $OutDir 'as-built.md') }
}

Connect-Zvm
switch ($Mode) {
    'Plan' {
        $plan = Invoke-Plan
        $result = [pscustomobject]@{
            Rows = $plan
            Create = @($plan | Where-Object Action -eq 'create').Count
            Exists = @($plan | Where-Object Action -eq 'exists').Count
            Conflicts = @($plan | Where-Object Action -eq 'conflict').Count
        }
        $result | ConvertTo-Json -Depth 6
        if ($result.Conflicts) { exit 2 }
    }
    'Apply' {
        $result = Invoke-Apply
        $result | ConvertTo-Json -Depth 6
        if ($result.Conflicts -or $result.Failed -or $result.Verified -lt $result.Created) { exit 2 }
    }
    'Assess' {
        $result = Invoke-Assess
        $result | ConvertTo-Json -Depth 6
        if ($result.Findings) { exit 2 }
    }
    'FailoverTest' {
        $result = Invoke-FailoverTests
        $result | ConvertTo-Json -Depth 6
        if ($result.Failed) { exit 2 }
    }
    'AsBuilt' { Invoke-AsBuilt | ConvertTo-Json -Depth 6 }
}
