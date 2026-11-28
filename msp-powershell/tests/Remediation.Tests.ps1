#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# The remediation decision (a pure function over the rules table), the runbook against the stand-in servers with a FAKE executor, and 25 seeded random worlds checked against the Python oracle.
# The real executor (Invoke-MspWindowsAction) is not run here: see WindowsAction.Tests.ps1.

BeforeAll {
    . $PSScriptRoot/TestHelpers.ps1
    Import-Module (Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1') -Force
    $script:s = Open-MspStandIn

    function ConvertTo-Alert([hashtable]$Spec) {
        $base = @{ uid = '22222222-aaaa-bbbb-cccc-000000000001'; deviceId = 1; sourceType = 'CONDITION_AGENT_DISK_FREE_SPACE'; sourceName = 'Disk free space low'
            subject = 'Free space below 10 percent'; severity = 'MAJOR'; device = @{ id = 1; organizationId = 1; displayName = 'SRV-01'; offline = $false; nodeClass = 'WINDOWS_SERVER' } }
        foreach ($k in $Spec.Keys) { $base[$k] = $Spec[$k] }
        [pscustomobject](ConvertTo-Json $base -Depth 6 | ConvertFrom-Json)
    }

    function Get-Marker([string]$Uid) { '[NJ ' + (($Uid -replace '-', '').ToLowerInvariant().Substring(0, 8)) + ']' }

    # An executor that records what it was asked, and clears the alert on the stand-in when the test says the fix works.
    function Get-FakeExecutor($StandIn, $Heal, $Log) {
        { param($Action, $Alert, $Service)
            $Log.Add([pscustomobject]@{ Action = $Action; Uid = $Alert.uid; Service = $Service })
            if ([string]$Heal[$Alert.uid] -eq 'throw') { throw 'boom' }
            if ($Heal[$Alert.uid] -eq $true) {
                $null = Invoke-RestMethod -Method POST -Uri ($StandIn.Info.control + '/control/clear-alert') -ContentType 'application/json' -Body (@{ uid = $Alert.uid } | ConvertTo-Json -Compress)
            }
            [pscustomobject]@{ Succeeded = $true; Detail = "ran $Action" }
        }.GetNewClosure()
    }
}

AfterAll { Close-MspStandIn -StandIn $script:s }

Describe 'Resolve-MspRemediationAction' {
    It 'chooses <rule> for a <what>' -ForEach @(
        @{ what = 'low disk on a server'; rule = 'disk-space-low'; action = 'clear-temp-files'; spec = @{} }
        @{ what = 'disk usage alert on a workstation'; rule = 'disk-space-low'; action = 'clear-temp-files'; spec = @{ sourceType = 'CONDITION_AGENT_DISK_USAGE'; device = @{ offline = $false; nodeClass = 'WINDOWS_WORKSTATION' } } }
        @{ what = 'stopped service on the allowlist'; rule = 'service-stopped'; action = 'restart-service'; spec = @{ sourceType = 'CONDITION_WINDOWS_SERVICE_STATE_CHANGED'; subject = "Service 'Spooler' stopped" } }
        @{ what = 'DNS check failing'; rule = 'dns-drift'; action = 'reset-dns'; spec = @{ sourceType = 'CONDITION_DNS'; subject = 'DNS lookup failed' } }
        @{ what = 'time drift script result'; rule = 'ntp-drift'; action = 'resync-time'; spec = @{ sourceType = 'CONDITION_SCRIPT_RESULT'; sourceName = 'NTP drift check'; subject = 'Offset 12 s' } }
    ) {
        $d = Resolve-MspRemediationAction -Alert (ConvertTo-Alert $spec)
        $d.Decision | Should -Be 'Run'
        $d.RuleId | Should -Be $rule
        $d.Action | Should -Be $action
    }
    It 'sends a <why> to a person, and the same alert without the defect runs' -ForEach @(
        @{ why = 'source type no rule covers'; bad = @{ sourceType = 'CONDITION_AGENT_CPU' }; reason = 'no-rule'; good = @{} }
        @{ why = 'script result that is not about time'; bad = @{ sourceType = 'CONDITION_SCRIPT_RESULT'; sourceName = 'Backup script'; subject = 'failed' }; reason = 'no-rule'; good = @{ sourceType = 'CONDITION_SCRIPT_RESULT'; sourceName = 'Clock drift'; subject = 'failed' } }
        @{ why = 'reboot request (high risk)'; bad = @{ sourceType = 'UI_MESSAGE_ACTION_REBOOT' }; reason = 'high-risk'; good = @{} }
        @{ why = 'device that is offline'; bad = @{ device = @{ offline = $true } }; reason = 'device-offline'; good = @{} }
        @{ why = 'Linux server'; bad = @{ device = @{ offline = $false; nodeClass = 'LINUX_SERVER' } }; reason = 'node-class'; good = @{} }
        @{ why = 'device with no node class'; bad = @{ device = @{ offline = $false; nodeClass = $null } }; reason = 'node-class'; good = @{} }
        @{ why = 'service not on the allowlist'; bad = @{ sourceType = 'CONDITION_WINDOWS_SERVICE_STATE_CHANGED'; subject = "Service 'Dhcp' stopped" }; reason = 'service-not-allowlisted'; good = @{ sourceType = 'CONDITION_WINDOWS_SERVICE_STATE_CHANGED'; subject = "Service 'BITS' stopped" } }
        @{ why = 'service alert that names no service'; bad = @{ sourceType = 'CONDITION_WINDOWS_SERVICE_STATE_CHANGED'; subject = 'A service stopped' }; reason = 'service-not-allowlisted'; good = @{ sourceType = 'CONDITION_WINDOWS_SERVICE_STATE_CHANGED'; subject = "Service 'BITS' stopped" } }
        @{ why = 'service alert with empty quotes'; bad = @{ sourceType = 'CONDITION_WINDOWS_SERVICE_STATE_CHANGED'; subject = "Service '' stopped" }; reason = 'service-not-allowlisted'; good = @{ sourceType = 'CONDITION_WINDOWS_SERVICE_STATE_CHANGED'; subject = "Service 'BITS' stopped" } }
    ) {
        (Resolve-MspRemediationAction -Alert (ConvertTo-Alert $good)).Decision | Should -Be 'Run'
        $d = Resolve-MspRemediationAction -Alert (ConvertTo-Alert $bad)
        $d.Decision | Should -Be 'Ticket'
        $d.Reason | Should -Be $reason
    }
    It 'returns the allowlist spelling of a service named in another case' {
        $d = Resolve-MspRemediationAction -Alert (ConvertTo-Alert @{ sourceType = 'CONDITION_WINDOWS_SERVICE_STATE_CHANGED'; subject = "Service 'spooler' stopped" })
        $d.Service | Should -BeExactly 'Spooler'
    }
    It 'lets the first matching rule decide and never falls through to a later one' {
        InModuleScope MspAutomation {
            $rules = Get-MspRuleSet -Name remediation
            $risky = $rules.rules | Where-Object id -EQ 'reboot-needed'
            $safe = [pscustomobject]@{ id = 'later'; sourceTypes = @('UI_MESSAGE_ACTION_REBOOT'); action = 'reset-dns'; risk = 'low'; nodeClasses = @('WINDOWS_SERVER') }
            $rules.rules = @($risky, $safe)
            $alert = [pscustomobject]@{ sourceType = 'UI_MESSAGE_ACTION_REBOOT'; device = [pscustomobject]@{ offline = $false; nodeClass = 'WINDOWS_SERVER' } }
            (Resolve-MspRemediationAction -Alert $alert -Rules $rules).Reason | Should -Be 'high-risk'
            $rules.rules = @($safe, $risky)
            (Resolve-MspRemediationAction -Alert $alert -Rules $rules).Decision | Should -Be 'Run'   # positive control: the order is what decided
        }
    }
}

Describe 'Invoke-MspAlertRemediation' {
    BeforeAll {
        function Open-World($Alerts, $Tickets = @()) {
            Send-MspWorld -StandIn $script:s -Alerts $Alerts -Tickets $Tickets
            $script:ninja = Get-MspTestNinjaSession -StandIn $script:s
            $script:cw = Get-MspTestCwSession -StandIn $script:s
        }
        function Run($Extra = @{}) {
            Invoke-MspAlertRemediation -NinjaSession $script:ninja -ConnectWiseSession $script:cw -Executor $script:exec @Extra
        }
    }
    BeforeEach {
        Mock -ModuleName MspAutomation Wait-MspInterval {}
        $script:log = [System.Collections.Generic.List[object]]::new()
        $script:heal = @{}
        $script:exec = Get-FakeExecutor -StandIn $script:s -Heal $script:heal -Log $script:log
        $script:uid = '33333333-aaaa-bbbb-cccc-000000000001'
        $script:spec = @{ uid = $script:uid; deviceId = 1; severity = 'MAJOR'; nodeClass = 'WINDOWS_SERVER'; deviceName = 'SRV-042' }
    }
    It 'fixes an alert, checks it, and opens no ticket' {
        $script:heal[$script:uid] = $true
        Open-World @($script:spec)
        $r = @(Run)
        $r.Count | Should -Be 1
        $r[0].Outcome | Should -Be 'Remediated'
        $r[0].Verified | Should -BeTrue
        $r[0].Checks | Should -Be 1
        $script:log | Should -HaveCount 1
        $script:log[0].Action | Should -Be 'clear-temp-files'
        @((Get-MspStandInState -StandIn $script:s).writes).Count | Should -Be 0
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 1 -Exactly -ParameterFilter { $Seconds -eq 20 }
    }
    It 'opens a ticket one level more urgent when the alert is still there after three checks, and trusts the alert list over the executor' {
        Open-World @($script:spec)   # the executor reports Succeeded = true but does not clear the alert
        $r = @(Run)
        $r[0].Outcome | Should -Be 'RemediationFailed'
        $r[0].Checks | Should -Be 3
        $r[0].Level | Should -Be 1
        $state = Get-MspStandInState -StandIn $script:s
        $ticket = @($state.tickets)[0]
        $ticket.summary | Should -BeLike '[[]NJ 33333333] Free space below 10 percent on SRV-042'
        $ticket.priority.id | Should -Be 1
        (@($state.notes.PSObject.Properties.Value[0]).text) | Should -BeLike '*still active after 3 check(s)*ran clear-temp-files*'
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 3 -Exactly -ParameterFilter { $Seconds -eq 20 }
    }
    It 'treats an executor that throws as a failed attempt and still opens the ticket' {
        $script:heal[$script:uid] = 'throw'
        Open-World @($script:spec)
        $r = @(Run)
        $r[0].Outcome | Should -Be 'RemediationFailed'
        $r[0].Detail | Should -BeLike 'the executor threw*'
        @((Get-MspStandInState -StandIn $script:s).tickets).Count | Should -Be 1
    }
    It 'gives an alert no rule covers a ticket at its severity, and never calls the executor' {
        Open-World @(@{ uid = $script:uid; deviceId = 1; sourceType = 'CONDITION_AGENT_CPU'; severity = 'MINOR'; nodeClass = 'WINDOWS_SERVER'; deviceName = 'SRV-042' })
        $r = @(Run)
        $r[0].Outcome | Should -Be 'Ticketed'
        $r[0].Reason | Should -Be 'no-rule'
        $r[0].Level | Should -Be 4
        $script:log | Should -HaveCount 0
        @((Get-MspStandInState -StandIn $script:s).tickets)[0].priority.id | Should -Be 4
    }
    It 'makes one automatic attempt per alert: an open ticket for it stops a second' {
        Open-World @($script:spec) @(@{ id = 50; summary = "$(Get-Marker $script:uid) Free space below 10 percent on SRV-042"; priorityId = 2 })
        $r = @(Run)
        $r[0].Reason | Should -Be 'already-ticketed'
        $r[0].Outcome | Should -Be 'Unchanged'
        $script:log | Should -HaveCount 0
        @((Get-MspStandInState -StandIn $script:s).writes).Count | Should -Be 0
    }
    It 'raises an existing ticket only when the alert is more urgent, with a note' {
        Open-World @($script:spec) @(@{ id = 50; summary = "$(Get-Marker $script:uid) older"; priorityId = 4 })
        $r = @(Run)
        $r[0].Outcome | Should -Be 'TicketRaised'
        $state = Get-MspStandInState -StandIn $script:s
        @($state.tickets)[0].priority.id | Should -Be 2
        @($state.writes).method | Should -Be @('PATCH', 'POST')
    }
    It 'ignores a CLOSED ticket with the same marker: the alert runs and gets a new ticket if it fails' {
        Open-World @($script:spec) @(@{ id = 50; summary = "$(Get-Marker $script:uid) old and closed"; priorityId = 4; closed = $true })
        $r = @(Run)
        $script:log | Should -HaveCount 1
        $r[0].Outcome | Should -Be 'RemediationFailed'
        @((Get-MspStandInState -StandIn $script:s).tickets).Count | Should -Be 2
    }
    It 'stops running actions after the budget and tickets the rest' {
        $alerts = 1..3 | ForEach-Object { @{ uid = ('44444444-aaaa-bbbb-cccc-00000000000{0}' -f $_); deviceId = $_; severity = 'MODERATE'; nodeClass = 'WINDOWS_SERVER'; deviceName = "SRV-0$_" } }
        $alerts | ForEach-Object { $script:heal[$_.uid] = $true }
        Open-World $alerts
        $r = @(Run -Extra @{ MaxActions = 2 })
        @($r.Outcome) | Should -Be @('Remediated', 'Remediated', 'Ticketed')
        $r[2].Reason | Should -Be 'action-budget'
        $script:log | Should -HaveCount 2
    }
    It 'with a budget of 3 the same three alerts all run (positive control for the budget)' {
        $alerts = 1..3 | ForEach-Object { @{ uid = ('44444444-aaaa-bbbb-cccc-00000000000{0}' -f $_); deviceId = $_; severity = 'MODERATE'; nodeClass = 'WINDOWS_SERVER'; deviceName = "SRV-0$_" } }
        $alerts | ForEach-Object { $script:heal[$_.uid] = $true }
        Open-World $alerts
        @((Run -Extra @{ MaxActions = 3 }).Outcome) | Should -Be @('Remediated', 'Remediated', 'Remediated')
    }
    It 'under -WhatIf runs nothing and writes nothing' {
        Open-World @($script:spec, @{ uid = '55555555-aaaa-bbbb-cccc-000000000002'; deviceId = 2; sourceType = 'CONDITION_AGENT_CPU'; nodeClass = 'WINDOWS_SERVER'; deviceName = 'SRV-02' })
        $r = @(Run -Extra @{ WhatIf = $true })
        @($r.Outcome) | Should -Be @('WhatIf', 'WhatIf')
        $script:log | Should -HaveCount 0
        @((Get-MspStandInState -StandIn $script:s).writes).Count | Should -Be 0
        # the same world without -WhatIf does write
        @((Run).Outcome) | Should -Be @('RemediationFailed', 'Ticketed')
        @((Get-MspStandInState -StandIn $script:s).writes).Count | Should -BeGreaterThan 0
    }
    It 'cuts a long ticket summary to 100 characters' {
        Open-World @(@{ uid = $script:uid; deviceId = 1; sourceType = 'CONDITION_AGENT_CPU'; subject = ('very long ' * 20); nodeClass = 'WINDOWS_SERVER'; deviceName = 'SRV-042' })
        $null = @(Run)
        @((Get-MspStandInState -StandIn $script:s).tickets)[0].summary.Length | Should -BeLessOrEqual 100
    }
    It 'files the ticket under the company the alert device belongs to, else the default' {
        Open-World @(
            @{ uid = '66666666-aaaa-bbbb-cccc-000000000001'; deviceId = 1; sourceType = 'CONDITION_AGENT_CPU'; org = 2; deviceName = 'A-01' }
            @{ uid = '77777777-aaaa-bbbb-cccc-000000000002'; deviceId = 2; sourceType = 'CONDITION_AGENT_CPU'; org = 9; deviceName = 'B-01' }
        )
        $null = @(Run)
        @((Get-MspStandInState -StandIn $script:s).writes | Where-Object { $_.route -eq '/service/tickets' }).body.company.id | Should -Be @(6, 5)
    }
    It 'takes alerts from the pipeline' {
        $script:heal[$script:uid] = $true
        Open-World @($script:spec)
        $alerts = @(Get-NinjaAlert -Session $script:ninja)
        $r = @($alerts | Invoke-MspAlertRemediation -NinjaSession $script:ninja -ConnectWiseSession $script:cw -Executor $script:exec)
        $r[0].Outcome | Should -Be 'Remediated'
    }
}

Describe 'Seeded random worlds against the Python oracle' {
    BeforeAll {
        $script:seen = [System.Collections.Generic.HashSet[string]]::new()
        function Get-World([int]$Seed) {
            $rnd = [System.Random]::new($Seed)
            function Pick($items) { $items[$rnd.Next(0, $items.Count)] }
            $types = @(
                @{ t = 'CONDITION_AGENT_DISK_FREE_SPACE'; n = 'Disk free space low'; subjects = @('Free space below 10 percent', ('Free space below 5 percent on a very long volume name ' * 3)) }
                @{ t = 'CONDITION_AGENT_DISK_USAGE'; n = 'Disk usage'; subjects = @('Usage above 90 percent') }
                @{ t = 'CONDITION_WINDOWS_SERVICE_STATE_CHANGED'; n = 'Service state'; subjects = @("Service 'Spooler' stopped", "Service 'spooler' stopped", "Service 'Dhcp' stopped", 'Service stopped', "Service '' stopped", "Service 'BITS' is not running") }
                @{ t = 'CONDITION_DNS'; n = 'DNS check'; subjects = @('Lookup failed') }
                @{ t = 'CONDITION_SCRIPT_RESULT'; n = (Pick @('NTP drift check', 'Clock drift', 'Backup script', 'W32Time sync', 'Printer queue')); subjects = @('Offset 12 s', 'exit code 1') }
                @{ t = 'UI_MESSAGE_ACTION_REBOOT'; n = 'Reboot'; subjects = @('Reboot required') }
                @{ t = 'CONDITION_AGENT_CPU'; n = 'CPU'; subjects = @('CPU above 95 percent', $null) }
                @{ t = 'AGENT_OFFLINE'; n = 'Offline'; subjects = @('Agent offline') }
            )
            $count = $rnd.Next(4, 13)
            $prefixes = [System.Collections.Generic.HashSet[int]]::new()
            $alerts = [System.Collections.Generic.List[object]]::new()
            $tickets = [System.Collections.Generic.List[object]]::new()
            $heal = @{}
            for ($i = 1; $i -le $count; $i++) {
                do { $p = $rnd.Next(0x10000000, 0x7fffffff) } until ($prefixes.Add($p))
                $uid = '{0:x8}-0000-4000-8000-{1:x12}' -f $p, $i
                $type = Pick $types
                $spec = [ordered]@{
                    uid = $uid; deviceId = $i; sourceType = $type.t; sourceName = $type.n; subject = (Pick $type.subjects)
                    severity = (Pick @('CRITICAL', 'MAJOR', 'MODERATE', 'MINOR', 'NONE', 'major', $null))
                    org = (Pick @(1, 2, 3)); deviceName = (Pick @('SRV-042', 'WS-17', 'DC-01', $null))
                    offline = ($rnd.Next(0, 100) -lt 15); heals = ($rnd.Next(0, 2) -eq 0)
                }
                $nodeClass = Pick @('WINDOWS_SERVER', 'WINDOWS_SERVER', 'WINDOWS_WORKSTATION', 'LINUX_SERVER', 'MAC', $null)
                if ($nodeClass) { $spec.nodeClass = $nodeClass }
                $alerts.Add($spec)
                $heal[$uid] = if (-not $spec.heals -and $rnd.Next(0, 3) -eq 0) { 'throw' } else { [bool]$spec.heals }
                if ($rnd.Next(0, 100) -lt 25) {
                    $tickets.Add([ordered]@{ id = $tickets.Count + 1; summary = "$(Get-Marker $uid) earlier"; priorityId = (Pick @(1, 2, 3, 4, $null)); closed = ($rnd.Next(0, 3) -eq 0) })
                }
            }
            $tickets.Add([ordered]@{ id = $tickets.Count + 1; summary = 'Printer is offline'; priorityId = 3; closed = $false })
            [pscustomobject]@{ Seed = $Seed; Alerts = $alerts; Tickets = $tickets; Heal = $heal; MaxActions = (Pick @(1, 2, 3, 25)) }
        }
    }
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }

    It 'seed <seed>: every decision, outcome, level and the final tickets match the oracle' -ForEach (1..25 | ForEach-Object { @{ seed = $_ } }) {
        $w = Get-World -Seed $seed
        Send-MspWorld -StandIn $script:s -Alerts $w.Alerts -Tickets $w.Tickets
        $ninja = Get-MspTestNinjaSession -StandIn $script:s
        $cw = Get-MspTestCwSession -StandIn $script:s
        $log = [System.Collections.Generic.List[object]]::new()
        $exec = Get-FakeExecutor -StandIn $script:s -Heal $w.Heal -Log $log
        $got = @(Invoke-MspAlertRemediation -NinjaSession $ninja -ConnectWiseSession $cw -Executor $exec -MaxActions $w.MaxActions)

        $oracleWorld = @{ alerts = @($w.Alerts | ForEach-Object { $a = @{}; foreach ($k in $_.Keys) { $a[$k] = $_[$k] }; $a.heals = ($w.Heal[$_.uid] -eq $true); $a }); tickets = @($w.Tickets); maxActions = $w.MaxActions }
        $want = Invoke-MspOracle -Kind remediate -World $oracleWorld

        $got.Count | Should -Be @($want.results).Count
        for ($i = 0; $i -lt $got.Count; $i++) {
            $line = '{0} {1} {2} {3}' -f $got[$i].Decision, $got[$i].Reason, $got[$i].Outcome, $got[$i].Level
            $wantLine = '{0} {1} {2} {3}' -f $want.results[$i].decision, $want.results[$i].reason, $want.results[$i].outcome, $want.results[$i].level
            $line | Should -BeExactly $wantLine -Because "alert $($got[$i].Uid) in seed $seed"
        }
        $log.Count | Should -Be $want.actionsRun
        foreach ($r in $got) { $null = $script:seen.Add("outcome:$($r.Outcome)"); $null = $script:seen.Add("reason:$($r.Reason)") }
        if (@($got | Where-Object { $_.Detail -like 'the executor threw*' }).Count) { $null = $script:seen.Add('executor:threw') }

        $state = Get-MspStandInState -StandIn $script:s
        $have = @($state.tickets | ForEach-Object {
                $notes = if ($state.notes.PSObject.Properties[[string]$_.id]) { @($state.notes.([string]$_.id)).Count } else { 0 }
                $pid2 = if ($_.priority) { $_.priority.id } else { -1 }
                '{0}|{1}|{2}|{3}' -f $_.summary, $pid2, $notes, ([bool]$_.closedFlag)
            })
        $expect = @($want.tickets | ForEach-Object { '{0}|{1}|{2}|{3}' -f $_[0], $(if ($null -eq $_[1]) { -1 } else { $_[1] }), $_[2], $_[3] })
        [Array]::Sort($have, [StringComparer]::Ordinal)
        [Array]::Sort($expect, [StringComparer]::Ordinal)
        ($have -join "`n") | Should -BeExactly ($expect -join "`n")
    }
    It 'the 25 worlds reached every outcome and every reason, and an executor that throws (so the comparison is not vacuous)' {
        $needed = 'outcome:Remediated', 'outcome:RemediationFailed', 'outcome:Ticketed', 'outcome:TicketRaised', 'outcome:Unchanged',
            'reason:rule-matched', 'reason:no-rule', 'reason:high-risk', 'reason:device-offline', 'reason:node-class', 'reason:service-not-allowlisted', 'reason:already-ticketed', 'reason:action-budget', 'executor:threw'
        $missing = @($needed | Where-Object { -not $script:seen.Contains($_) })
        $missing | Should -HaveCount 0 -Because "these were never produced: $($missing -join ', ')"
    }
}
