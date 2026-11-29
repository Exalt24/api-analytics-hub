#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# The run log (one JSON line per automation decision, no secrets) and Get-MspAutomationReport: success rate, alerts auto-resolved against ticketed, failed attempts and reasons, the minutes estimate and
# whether the service level targets are met, in the Prometheus text format too. The report is checked by hand on a known log and by 40 seeded random logs against tests/msp_oracle_report.py.

BeforeAll {
    . $PSScriptRoot/TestHelpers.ps1
    Import-Module (Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1') -Force
    $script:s = Open-MspStandIn
    $script:dir = Join-Path ([System.IO.Path]::GetTempPath()) "msp-obs-$([guid]::NewGuid().ToString('N'))"
    $null = New-Item -ItemType Directory -Path $script:dir

    function Get-LogPath { Join-Path $script:dir "$([guid]::NewGuid().ToString('N')).jsonl" }
    function Write-LogFile([string]$Path, [object[]]$Rows) {
        $lines = foreach ($r in $Rows) {
            if ($r -is [string]) { $r; continue }
            $rec = [ordered]@{ ts = '2026-11-29T10:00:00Z'; run = 'abc'; function = 'f'; kind = 'alert'; target = 'SRV-01'; action = 'clear-temp-files'; result = 'success'; reason = ''; ticket = $false }
            foreach ($k in $r.Keys) { $rec[$k] = $r[$k] }
            ConvertTo-Json -InputObject $rec -Compress
        }
        [System.IO.File]::WriteAllText($Path, (($lines -join "`n") + "`n"), [System.Text.UTF8Encoding]::new($false))
    }
}

AfterAll {
    Close-MspStandIn -StandIn $script:s
    Remove-Item -LiteralPath $script:dir -Recurse -Force -ErrorAction SilentlyContinue
}

Describe 'The run log' {
    It 'appends one record per call with a fixed set of fields, as a UTF-8 line with no BOM' {
        $path = Get-LogPath
        InModuleScope MspAutomation -Parameters @{ path = $path } {
            param($path)
            Write-MspRunLog -Path $path -RunId 'r1' -FunctionName 'Invoke-X' -Kind alert -Target 'SRV-01' -Action 'clear-temp-files' -Result success -Reason 'verified' -Ticket $false
            Write-MspRunLog -Path $path -RunId 'r1' -FunctionName 'Invoke-X' -Kind patch -Target 'SRV-02' -Action 'patch-device' -Result failure -Reason 'install-failed' -Ticket $true
        }
        $bytes = [System.IO.File]::ReadAllBytes($path)
        ($bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB) | Should -BeFalse
        $text = [System.IO.File]::ReadAllText($path)
        $text | Should -Not -Match "`r"
        $lines = @($text.TrimEnd("`n") -split "`n")
        $lines.Count | Should -Be 2
        $rec = $lines[1] | ConvertFrom-Json
        @($rec.PSObject.Properties.Name) | Should -Be @('ts', 'run', 'function', 'kind', 'target', 'action', 'result', 'reason', 'ticket')
        $rec.ticket | Should -BeTrue
        $rec.result | Should -Be 'failure'
        ([datetimeoffset]$rec.ts).Year | Should -BeGreaterThan 2025
    }
    It 'writes nothing when it is given no path, and creates the folder when it is given a new one' {
        InModuleScope MspAutomation { { Write-MspRunLog -Path '' -RunId 'r' -FunctionName 'f' -Kind alert -Target 't' -Action 'a' -Result success } | Should -Not -Throw }
        $nested = Join-Path $script:dir 'a/b/log.jsonl'
        InModuleScope MspAutomation -Parameters @{ nested = $nested } { param($nested) Write-MspRunLog -Path $nested -RunId 'r' -FunctionName 'f' -Kind alert -Target 't' -Action 'a' -Result success }
        Test-Path -LiteralPath $nested | Should -BeTrue
    }
    It 'removes a credential, a secret assignment and control characters from a text, and cuts it to 300 characters' -ForEach @(
        @{ text = 'failed with Authorization: Bearer abcdefghijklmnop1234'; absent = 'abcdefghijklmnop1234' }
        @{ text = 'sent Basic dXNlcjpwYXNzd29yZA== to the host'; absent = 'dXNlcjpwYXNzd29yZA' }
        @{ text = 'the call used password=hunter2 and failed'; absent = 'hunter2' }
        @{ text = 'client_secret: s3cr3t-value-here'; absent = 's3cr3t-value-here' }
        @{ text = 'token=ghp_abcdef123456'; absent = 'ghp_abcdef123456' }
        @{ text = 'api_key = k-12345'; absent = 'k-12345' }
    ) {
        InModuleScope MspAutomation -Parameters @{ text = $text; absent = $absent } {
            param($text, $absent)
            $clean = ConvertTo-MspSafeText -Text $text
            $clean | Should -Not -BeLike "*$absent*"
            $clean | Should -BeLike '*redacted*'
        }
    }
    It 'keeps an ordinary text, cuts a long one and flattens line breaks' {
        InModuleScope MspAutomation {
            ConvertTo-MspSafeText -Text 'disk space low on SRV-042' | Should -Be 'disk space low on SRV-042'
            (ConvertTo-MspSafeText -Text ('x' * 500)).Length | Should -Be 300
            ConvertTo-MspSafeText -Text "line one`r`nline two`ttab" | Should -Be 'line one line two tab'
            ConvertTo-MspSafeText -Text $null | Should -Be ''
        }
    }
    It 'is written by the remediation runbook with the alert, the action, the result and whether a ticket was opened, and not under -WhatIf' {
        Mock -ModuleName MspAutomation Wait-MspInterval {}
        $healed = '88888881-aaaa-bbbb-cccc-000000000001'
        $stuck = '88888882-aaaa-bbbb-cccc-000000000002'
        $nothing = '88888883-aaaa-bbbb-cccc-000000000003'
        $alerts = @(
            @{ uid = $healed; deviceId = 1; severity = 'MAJOR'; deviceName = 'SRV-01'; nodeClass = 'WINDOWS_SERVER' }
            @{ uid = $stuck; deviceId = 2; severity = 'MAJOR'; deviceName = 'SRV-02'; nodeClass = 'WINDOWS_SERVER' }
            @{ uid = $nothing; deviceId = 3; sourceType = 'CONDITION_AGENT_CPU'; severity = 'MINOR'; deviceName = 'SRV-03' }
        )
        Send-MspWorld -StandIn $script:s -Alerts $alerts
        $ninja = Get-MspTestNinjaSession -StandIn $script:s
        $cw = Get-MspTestCwSession -StandIn $script:s
        $ctl = $script:s.Info.control
        $exec = { param($Action, $Alert, $Service) $null = $Action, $Service; if ($Alert.uid -eq $healed) { $null = Invoke-RestMethod -Method POST -Uri ($ctl + '/control/clear-alert') -ContentType 'application/json' -Body (@{ uid = $Alert.uid } | ConvertTo-Json -Compress) } }.GetNewClosure()
        $path = Get-LogPath
        $null = @(Invoke-MspAlertRemediation -NinjaSession $ninja -ConnectWiseSession $cw -Executor $exec -RunLog $path -WhatIf)
        Test-Path -LiteralPath $path | Should -BeFalse
        $null = @(Invoke-MspAlertRemediation -NinjaSession $ninja -ConnectWiseSession $cw -Executor $exec -RunLog $path)
        $rows = @(Get-Content -LiteralPath $path | ForEach-Object { $_ | ConvertFrom-Json })
        $rows.Count | Should -Be 3
        @($rows | ForEach-Object { '{0}:{1}:{2}:{3}' -f $_.action, $_.result, $_.ticket, $_.kind }) | Should -Be @('clear-temp-files:success:False:alert', 'clear-temp-files:failure:True:alert', 'none:ticketed:True:alert')
        $rows[0].target | Should -BeLike 'SRV-01 [[]NJ 88888881]'
        $rows[1].reason | Should -Be 'rule-matched'
        ($rows | ConvertTo-Json) | Should -Not -Match 'Bearer|password|client_secret'
    }
}

Describe 'Get-MspAutomationReport' {
    It 'counts a known log by hand: attempts, success rate, alerts auto-resolved against ticketed, failed attempts and their reasons' {
        $path = Get-LogPath
        $rows = @(
            1..6 | ForEach-Object { @{ kind = 'alert'; result = 'success'; action = 'clear-temp-files'; ts = "2026-11-29T10:0$_`:00Z" } }
            @{ kind = 'alert'; result = 'failure'; action = 'reset-dns'; reason = 'rule-matched'; target = 'SRV-07'; ticket = $true }
            @{ kind = 'alert'; result = 'failure'; action = 'reset-dns'; reason = 'rule-matched'; target = 'SRV-08'; ticket = $true }
            @{ kind = 'alert'; result = 'ticketed'; action = 'none'; reason = 'no-rule' }
            @{ kind = 'alert'; result = 'ticketed'; action = 'none'; reason = 'high-risk' }
            @{ kind = 'alert'; result = 'unchanged'; action = 'none'; reason = 'already-ticketed' }
            @{ kind = 'patch'; result = 'success'; action = 'patch-device' }
            @{ kind = 'patch'; result = 'skipped'; action = 'patch-device'; reason = 'outside-window' }
            @{ kind = 'onboarding'; result = 'failure'; action = 'onboard-user'; reason = 'facts:mailbox'; target = 'ada@acme.example' }
            @{ kind = 'onboarding'; result = 'refused'; action = 'onboard-user'; reason = 'already-exists' }
            @{ kind = 'rollback'; result = 'success'; action = 'rollback' }
            @{ kind = 'rollback'; result = 'failure'; action = 'rollback'; reason = 'facts:account-blocked' }
            'this line is not JSON'
            '{"ts":"2026-11-29T10:00:00Z","kind":"nonsense","result":"success"}'
            '42'
        )
        Write-LogFile $path $rows
        $r = Get-MspAutomationReport -LogPath $path
        $r.Records | Should -Be 17
        $r.SkippedLines | Should -Be 3
        $r.Attempts | Should -Be 12              # 6 + 2 alerts, 1 + 0 patch, 1 onboarding, 2 rollbacks
        $r.Successes | Should -Be 8
        $r.Failures | Should -Be 4
        $r.SuccessRatePercent | Should -Be 66    # 8 over 12, rounded down
        $r.Alerts.AutoResolved | Should -Be 6
        $r.Alerts.Ticketed | Should -Be 5        # two failures, two ticketed, one unchanged
        $r.Alerts.TicketReductionPercent | Should -Be 54      # 6 over 11, rounded down
        @($r.FailureReasons | ForEach-Object { '{0}x{1}' -f $_.Reason, $_.Count }) | Should -Be @('rule-matchedx2', 'facts:account-blockedx1', 'facts:mailboxx1')
        @($r.FailedAttempts).Count | Should -Be 4
        $r.FailedAttempts[0].Target | Should -Be 'SRV-07'
        $r.Rollbacks.Attempts | Should -Be 2
        $r.Rollbacks.SuccessRatePercent | Should -Be 50
        ($r.ByKind | Where-Object Kind -EQ 'patch').Skipped | Should -Be 1
    }
    It 'adds up the minutes from the table for successful actions only, labels them an assumption, and names an action the table does not price' {
        $path = Get-LogPath
        Write-LogFile $path @(
            @{ kind = 'alert'; result = 'success'; action = 'clear-temp-files' }, @{ kind = 'alert'; result = 'success'; action = 'reset-dns' }
            @{ kind = 'alert'; result = 'failure'; action = 'restart-service'; reason = 'x' }, @{ kind = 'patch'; result = 'success'; action = 'patch-device' }
            @{ kind = 'inventory'; result = 'success'; action = 'mystery-action' }
        )
        $r = Get-MspAutomationReport -LogPath $path
        $r.MinutesSavedEstimate | Should -Be 40          # 10 + 10 + 20, the failure and the unknown action add nothing
        $r.MinutesSavedBasis | Should -BeLike 'ASSUMPTION*not a measurement*'
        @($r.UnpricedActions) | Should -Be @('mystery-action')
        (Get-MspAutomationReport -LogPath $path -AsText) | Should -BeLike '*Technician minutes saved: about 40. ASSUMPTION*'
    }
    It 'judges each service level only with enough data: NoData below minAttempts, Met at the target, NotMet below it' {
        $enough = Get-LogPath
        Write-LogFile $enough @(@(1..19 | ForEach-Object { @{ kind = 'alert'; result = 'success'; action = 'reset-dns' } }) + @(@{ kind = 'alert'; result = 'failure'; action = 'reset-dns'; reason = 'r' }))
        $r = Get-MspAutomationReport -LogPath $enough
        ($r.Slo | Where-Object Name -EQ 'success-rate').Actual | Should -Be 95
        ($r.Slo | Where-Object Name -EQ 'success-rate').Status | Should -Be 'Met'          # 19 of 20 is exactly the 95 target
        $short = Get-LogPath
        Write-LogFile $short @(1..9 | ForEach-Object { @{ kind = 'alert'; result = 'success'; action = 'reset-dns' } })
        $shortLine = (Get-MspAutomationReport -LogPath $short).Slo | Where-Object Name -EQ 'success-rate'
        $shortLine.Status | Should -Be 'NoData'          # 100 percent of 9 is not enough data to call it met
        $shortLine.Actual | Should -Be 100
        $low = Get-LogPath
        Write-LogFile $low @(@(1..18 | ForEach-Object { @{ kind = 'alert'; result = 'success'; action = 'reset-dns' } }) + @(@{ kind = 'alert'; result = 'failure'; action = 'reset-dns'; reason = 'r' }, @{ kind = 'alert'; result = 'failure'; action = 'reset-dns'; reason = 'r' }))
        $lowSlo = (Get-MspAutomationReport -LogPath $low).Slo
        ($lowSlo | Where-Object Name -EQ 'success-rate').Status | Should -Be 'NotMet'          # 18 of 20 is 90
        ($lowSlo | Where-Object Name -EQ 'rollback-success').Status | Should -Be 'NoData'      # no rollback was tried
        ($lowSlo | Where-Object Name -EQ 'auto-resolve').Actual | Should -Be 90
    }
    It 'reads a service level file of its own and a minutes file of its own, and refuses a file that is malformed' {
        $path = Get-LogPath
        Write-LogFile $path @(@{ kind = 'alert'; result = 'success'; action = 'reset-dns' })
        $slo = Join-Path $script:dir 'slo.json'
        $minutes = Join-Path $script:dir 'minutes.json'
        Set-Content -LiteralPath $slo -Value '{"version":1,"successRateTarget":50,"minAttempts":1,"rollbackSuccessTarget":100,"autoResolveTarget":10}'
        Set-Content -LiteralPath $minutes -Value '{"version":1,"assumption":"ASSUMPTION: ours","minutesPerAction":{"reset-dns":3}}'
        $r = Get-MspAutomationReport -LogPath $path -SloPath $slo -TimeSavedPath $minutes
        ($r.Slo | Where-Object Name -EQ 'success-rate').Status | Should -Be 'Met'
        $r.MinutesSavedEstimate | Should -Be 3
        Set-Content -LiteralPath $slo -Value '{"version":1,"successRateTarget":150,"minAttempts":1,"rollbackSuccessTarget":100,"autoResolveTarget":10}'
        { Get-MspAutomationReport -LogPath $path -SloPath $slo } | Should -Throw '*successRateTarget*'
        Set-Content -LiteralPath $minutes -Value '{"version":1,"assumption":"a measurement","minutesPerAction":{"reset-dns":3}}'
        { Get-MspAutomationReport -LogPath $path -TimeSavedPath $minutes } | Should -Throw '*ASSUMPTION*'
        { Get-MspAutomationReport -LogPath (Join-Path $script:dir 'missing.jsonl') } | Should -Throw '*does not exist*'
    }
    It 'keeps the records inside -Since and -Until' {
        $path = Get-LogPath
        Write-LogFile $path @(
            @{ ts = '2026-11-01T00:00:00Z'; result = 'success' }, @{ ts = '2026-11-15T00:00:00Z'; result = 'success' }, @{ ts = '2026-11-20T00:00:00Z'; result = 'failure'; reason = 'r' }, @{ ts = '2026-12-01T00:00:00Z'; result = 'success' }
        )
        (Get-MspAutomationReport -LogPath $path).Records | Should -Be 4
        (Get-MspAutomationReport -LogPath $path -Since ([datetimeoffset]'2026-11-10T00:00:00Z')).Records | Should -Be 3
        $r = Get-MspAutomationReport -LogPath $path -Since ([datetimeoffset]'2026-11-10T00:00:00Z') -Until ([datetimeoffset]'2026-12-01T00:00:00Z')
        $r.Records | Should -Be 2
        $r.Failures | Should -Be 1
    }
    It 'writes the same counts in the Prometheus text format, and leaves a rate out when there is no data for it' {
        $path = Get-LogPath
        Write-LogFile $path @(@{ kind = 'alert'; result = 'success' }, @{ kind = 'alert'; result = 'success' }, @{ kind = 'alert'; result = 'ticketed'; action = 'none' }, @{ kind = 'patch'; result = 'failure'; action = 'patch-device'; reason = 'x' })
        $prom = Join-Path $script:dir 'metrics.prom'
        $null = Get-MspAutomationReport -LogPath $path -PrometheusPath $prom
        $text = [System.IO.File]::ReadAllText($prom)
        $text | Should -Not -Match "`r"
        $text | Should -BeLike '*# TYPE msp_automation_attempts_total counter*'
        $text | Should -BeLike '*msp_automation_attempts_total{kind="alert",result="success"} 2*'
        $text | Should -BeLike '*msp_automation_attempts_total{kind="alert",result="ticketed"} 1*'
        $text | Should -BeLike '*msp_automation_attempts_total{kind="patch",result="failure"} 1*'
        $text | Should -BeLike '*msp_automation_success_rate_percent 66*'
        $text | Should -BeLike '*msp_automation_alerts_total{outcome="auto_resolved"} 2*'
        $text | Should -BeLike '*msp_automation_alerts_total{outcome="ticketed"} 1*'
        $text | Should -BeLike '*msp_automation_ticket_reduction_percent 66*'
        $text | Should -BeLike '*msp_automation_minutes_saved_estimate 20*'
        $text | Should -Not -BeLike '*msp_automation_slo_met{*'                 # too few attempts to call any target met or not
        $empty = Get-LogPath
        Write-LogFile $empty @(@{ kind = 'patch'; result = 'skipped'; action = 'patch-device' })
        $null = Get-MspAutomationReport -LogPath $empty -PrometheusPath $prom
        $none = [System.IO.File]::ReadAllText($prom)
        ($none -split "`n" | Where-Object { $_ -match '^msp_automation_success_rate_percent ' }) | Should -BeNullOrEmpty
        $none | Should -BeLike '*msp_automation_alerts_total{outcome="auto_resolved"} 0*'
    }
}

Describe 'The report over every function that writes the log' {
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }
    It 'counts what a remediation run, a patch run, an onboarding, an offboarding, an inventory fix and a rollback each logged' {
        $path = Get-LogPath
        $sku = '11111111-aaaa-4aaa-8aaa-000000000001'
        $gAll = '7a3c5e10-0001-4c00-8000-000000000001'; $gHelp = '7a3c5e10-0001-4c00-8000-000000000002'
        $uid = '99999999-aaaa-bbbb-cccc-000000000001'
        Send-MspSeed -StandIn $script:s -World @{
            alerts = @(@{ uid = $uid; deviceId = 1; severity = 'MAJOR'; deviceName = 'SRV-01'; nodeClass = 'WINDOWS_SERVER' })
            devices = @(@{ id = 1; name = 'SRV-01'; org = 1; uid = 'uid-1' })
            patches = @(@{ deviceId = 1; id = 'p1'; status = 'APPROVED'; type = 'SECURITY_UPDATES'; severity = 'CRITICAL'; kind = 'os'; name = 'p' })
            graph = @{ skus = @(@{ skuId = $sku; partNumber = 'O365_BUSINESS_PREMIUM'; enabled = 5; grantsMailbox = $true })
                groups = @(@{ id = $gAll; name = 'All staff' }, @{ id = $gHelp; name = 'Helpdesk' }); users = @(@{ id = 'b0000000-0000-4000-8000-000000000001'; upn = 'boss@acme.example'; usageLocation = 'US' }) }
        }
        $ninja = Get-MspTestNinjaSession -StandIn $script:s -Management
        $cw = Get-MspTestCwSession -StandIn $script:s
        $graph = Get-MspTestGraphSession -StandIn $script:s
        $ctl = $script:s.Info.control
        $exec = { param($Action, $Alert, $Service) $null = $Action, $Service; $null = Invoke-RestMethod -Method POST -Uri ($ctl + '/control/clear-alert') -ContentType 'application/json' -Body (@{ uid = $Alert.uid } | ConvertTo-Json -Compress) }.GetNewClosure()
        $null = @(Invoke-MspAlertRemediation -NinjaSession $ninja -ConnectWiseSession $cw -Executor $exec -RunLog $path)
        $null = @(Invoke-MspPatchOrchestration -NinjaSession $ninja -ConnectWiseSession $cw -DeviceId 1 -At ([datetimeoffset]'2026-12-04T18:00:00Z') -RunLog $path)
        $on = Invoke-MspUserOnboarding -Session $graph -UserPrincipalName 'ada@acme.example' -DisplayName 'Ada' -Role technician -InitialPassword (Get-MspTestSecureString -Text 'Xy-12345-placeholder') -RunLog $path
        $off = Invoke-MspUserOffboarding -Session $graph -UserPrincipalName 'ada@acme.example' -RunLog $path
        $null = Undo-MspUserOffboarding -Session $graph -Snapshot $off.Snapshot -RunLog $path
        $null = Compare-MspInventory -NinjaSession $ninja -ConnectWiseSession $cw -Fix -RunLog $path
        $on.Outcome | Should -Be 'Complete'
        $r = Get-MspAutomationReport -LogPath $path
        @($r.ByKind | ForEach-Object { '{0}={1}' -f $_.Kind, $_.Successes }) | Should -Be @('alert=1', 'patch=1', 'onboarding=1', 'offboarding=1', 'inventory=1', 'rollback=1')
        $r.Failures | Should -Be 0
        $r.SuccessRatePercent | Should -Be 100
        $r.Alerts.TicketReductionPercent | Should -Be 100
        $r.MinutesSavedEstimate | Should -Be (10 + 20 + 45 + 40 + 15 + 0)
        (Get-Content -LiteralPath $path -Raw) | Should -Not -Match 'Xy-12345-placeholder|Bearer'
    }
}

Describe 'Seeded random logs against the Python oracle' {
    BeforeAll {
        $script:seen = [System.Collections.Generic.HashSet[string]]::new()
        function Get-RandomLog([int]$Seed) {
            $rnd = [System.Random]::new($Seed + 1100)
            function Pick($items) { $items[$rnd.Next(0, $items.Count)] }
            $kinds = 'alert', 'alert', 'alert', 'patch', 'onboarding', 'offboarding', 'inventory', 'rollback'
            $results = 'success', 'success', 'success', 'failure', 'ticketed', 'unchanged', 'skipped', 'refused'
            $actions = 'clear-temp-files', 'restart-service', 'reset-dns', 'resync-time', 'patch-device', 'onboard-user', 'offboard-user', 'inventory-fix', 'rollback', 'none', 'mystery'
            $reasons = '', 'rule-matched', 'install-failed', 'facts:mailbox', 'no-rule', 'still-pending'
            $base = [datetimeoffset]'2026-11-01T00:00:00Z'
            $lines = foreach ($i in 1..($rnd.Next(0, 60))) {
                if ($rnd.Next(0, 100) -lt 6) { Pick @('not json', '{"ts":"x"}', '{"kind":"alert","result":"success"}', '[1,2]', '{"ts":"2026-11-02T00:00:00Z","kind":"zzz","result":"success"}'); continue }
                ConvertTo-Json -Compress -InputObject ([ordered]@{ ts = $base.AddMinutes($rnd.Next(0, 60 * 24 * 40)).ToString("yyyy-MM-dd'T'HH:mm:ss'Z'"); run = 'r'; function = 'f'; kind = (Pick $kinds); target = "T-$i"; action = (Pick $actions); result = (Pick $results); reason = (Pick $reasons); ticket = $false })
            }
            $since = if ($rnd.Next(0, 3) -eq 0) { $base.AddDays($rnd.Next(1, 20)) } else { $null }
            $until = if ($rnd.Next(0, 3) -eq 0) { $base.AddDays($rnd.Next(20, 40)) } else { $null }
            @{ Lines = @($lines); Since = $since; Until = $until }
        }
        function ConvertTo-Stamp($Value) { if ($null -eq $Value) { '' } else { ([datetimeoffset]$Value).UtcDateTime.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'") } }
    }
    It 'seed <seed>: every count, rate, reason, minute, level and date matches the oracle' -ForEach (1..40 | ForEach-Object { @{ seed = $_ } }) {
        $w = Get-RandomLog $seed
        $path = Get-LogPath
        [System.IO.File]::WriteAllText($path, (($w.Lines -join "`n") + "`n"), [System.Text.UTF8Encoding]::new($false))
        $world = @{ lines = @($w.Lines) }
        $p = @{ LogPath = $path }
        if ($w.Since) { $world.since = $w.Since.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'"); $p.Since = $w.Since }
        if ($w.Until) { $world.until = $w.Until.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'"); $p.Until = $w.Until }
        $want = Invoke-MspOracle -Kind report -World $world
        $got = Get-MspAutomationReport @p
        $got.Records | Should -Be $want.records -Because "seed $seed"
        $got.SkippedLines | Should -Be $want.skippedLines
        $got.Attempts | Should -Be $want.attempts
        $got.Successes | Should -Be $want.successes
        $got.Failures | Should -Be $want.failures
        $got.SuccessRatePercent | Should -Be $want.successRate
        $got.Alerts.AutoResolved | Should -Be $want.auto
        $got.Alerts.Ticketed | Should -Be $want.ticketed
        $got.Alerts.TicketReductionPercent | Should -Be $want.reduction
        $got.MinutesSavedEstimate | Should -Be $want.minutes
        (@($got.UnpricedActions) -join ',') | Should -BeExactly (@($want.unpriced) -join ',')
        (@($got.FailureReasons | ForEach-Object { '{0}x{1}' -f $_.Reason, $_.Count }) -join ',') | Should -BeExactly (@($want.reasons | ForEach-Object { '{0}x{1}' -f $_[0], $_[1] }) -join ',')
        (@($got.ByKind | ForEach-Object { '{0}:{1}:{2}:{3}:{4}' -f $_.Kind, $_.Records, $_.Successes, $_.Failures, $_.Skipped }) -join ',') | Should -BeExactly (@($want.byKind | ForEach-Object { '{0}:{1}:{2}:{3}:{4}' -f $_.kind, $_.records, $_.successes, $_.failures, $_.skipped }) -join ',')
        (@($got.Slo | ForEach-Object { '{0}:{1}:{2}:{3}' -f $_.Name, $_.Target, $_.Actual, $_.Status }) -join ',') | Should -BeExactly (@($want.slo | ForEach-Object { '{0}:{1}:{2}:{3}' -f $_.name, $_.target, $_.actual, $_.status }) -join ',')
        '{0}|{1}|{2}' -f $got.Rollbacks.Attempts, $got.Rollbacks.Successes, $got.Rollbacks.SuccessRatePercent | Should -BeExactly ('{0}|{1}|{2}' -f $want.rollbacks[0], $want.rollbacks[1], $want.rollbacks[2])
        (ConvertTo-Stamp $got.From) | Should -BeExactly "$($want.from)"
        (ConvertTo-Stamp $got.To) | Should -BeExactly "$($want.to)"
        (@($got.FailedAttempts | ForEach-Object { '{0}|{1}|{2}|{3}' -f $_.Kind, $_.Target, $_.Action, $_.Reason }) -join ';') | Should -BeExactly (@($want.failed | ForEach-Object { '{0}|{1}|{2}|{3}' -f $_[0], $_[1], $_[2], $_[3] }) -join ';')
        foreach ($l in $got.Slo) { $null = $script:seen.Add("slo:$($l.Status)") }
        if ($got.SkippedLines -gt 0) { $null = $script:seen.Add('skipped-lines') }
        if (@($got.UnpricedActions).Count -gt 0) { $null = $script:seen.Add('unpriced') }
    }
    It 'the 40 logs reached Met, NotMet and NoData, damaged lines and an unpriced action (so the comparison is not vacuous)' {
        $needed = 'slo:Met', 'slo:NotMet', 'slo:NoData', 'skipped-lines', 'unpriced'
        $missing = @($needed | Where-Object { -not $script:seen.Contains($_) })
        $missing | Should -HaveCount 0 -Because "these were never produced: $($missing -join ', ')"
    }
}

Describe 'The service level and minutes files' {
    BeforeAll {
        function Test-FileLoad([string]$Name, [string]$Json) {
            $f = Join-Path $script:dir "$([guid]::NewGuid().ToString('N')).json"
            Set-Content -LiteralPath $f -Value $Json -Encoding utf8
            InModuleScope MspAutomation -Parameters @{ f = $f; n = $Name } { param($f, $n) Get-MspDataFile -Name $n -Path $f }
        }
    }
    It 'loads a good file, and refuses <why>' -ForEach @(
        @{ why = 'a version other than 1'; name = 'slo'; json = '{"version":2,"successRateTarget":95,"minAttempts":10,"rollbackSuccessTarget":100,"autoResolveTarget":40}'; message = '*version 1*' }
        @{ why = 'a target over 100'; name = 'slo'; json = '{"version":1,"successRateTarget":101,"minAttempts":10,"rollbackSuccessTarget":100,"autoResolveTarget":40}'; message = '*successRateTarget*' }
        @{ why = 'a negative target'; name = 'slo'; json = '{"version":1,"successRateTarget":95,"minAttempts":10,"rollbackSuccessTarget":-1,"autoResolveTarget":40}'; message = '*rollbackSuccessTarget*' }
        @{ why = 'a target that is a decimal'; name = 'slo'; json = '{"version":1,"successRateTarget":95,"minAttempts":10,"rollbackSuccessTarget":100,"autoResolveTarget":40.5}'; message = '*autoResolveTarget*' }
        @{ why = 'no minimum number of attempts'; name = 'slo'; json = '{"version":1,"successRateTarget":95,"minAttempts":0,"rollbackSuccessTarget":100,"autoResolveTarget":40}'; message = '*minAttempts*' }
        @{ why = 'a minutes figure that is negative'; name = 'timesaved'; json = '{"version":1,"assumption":"ASSUMPTION: x","minutesPerAction":{"reset-dns":-1}}'; message = '*minutes for*' }
        @{ why = 'a minutes figure over a day'; name = 'timesaved'; json = '{"version":1,"assumption":"ASSUMPTION: x","minutesPerAction":{"reset-dns":1441}}'; message = '*minutes for*' }
    ) {
        $good = if ($name -eq 'slo') { '{"version":1,"successRateTarget":95,"minAttempts":10,"rollbackSuccessTarget":100,"autoResolveTarget":40}' } else { '{"version":1,"assumption":"ASSUMPTION: x","minutesPerAction":{"reset-dns":3}}' }
        { Test-FileLoad $name $good } | Should -Not -Throw
        { Test-FileLoad $name $json } | Should -Throw $message
    }
}
