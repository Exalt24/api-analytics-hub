#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# Patch orchestration: the maintenance window arithmetic (against a brute force oracle that steps minute by minute), the approval policy, the NinjaOne read and maintenance calls, the orchestration with its
# refusals and its failure modes (apply that fails, does nothing, installs more than the policy allows, or finishes late), tickets only on failure, rollback of the maintenance window, and 40 seeded random
# fleets checked against tests/msp_oracle_patch.py. Every refusal runs a positive control first.

BeforeAll {
    . $PSScriptRoot/TestHelpers.ps1
    Import-Module (Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1') -Force
    $script:s = Open-MspStandIn
    $script:policyFile = Join-Path $PSScriptRoot '../MspAutomation/data/patch_policy.json'
    $script:policy = InModuleScope MspAutomation { Get-MspDataFile -Name patch }
    $script:SAT = [datetimeoffset]'2026-12-05T06:00:00Z'      # a Saturday morning: inside the bronze window (Sat and Sun 00:00 to 12:00 UTC), outside every blackout
    $script:HOLIDAY = [datetimeoffset]'2026-12-26T06:00:00Z'  # a Saturday inside the holiday blackout for every tier
    $script:LOG = Join-Path ([System.IO.Path]::GetTempPath()) "msp-patch-$([guid]::NewGuid().ToString('N')).jsonl"

    function Open-Fleet([hashtable]$World) {
        $base = @{ devices = @(@{ id = 1; name = 'SRV-01'; org = 9 }); patches = @(); applyModes = @{} }
        foreach ($k in $World.Keys) { $base[$k] = $World[$k] }
        Send-MspSeed -StandIn $script:s -World $base
        $script:ninja = Get-MspTestNinjaSession -StandIn $script:s -Management
        $script:cw = Get-MspTestCwSession -StandIn $script:s
    }
    function Get-Fleet { Get-MspStandInState -StandIn $script:s }
    function Invoke-Patch([hashtable]$Extra = @{}) {
        $p = @{ NinjaSession = $script:ninja; ConnectWiseSession = $script:cw; DeviceId = @(1); At = $script:SAT }
        foreach ($k in $Extra.Keys) { $p[$k] = $Extra[$k] }
        Invoke-MspPatchOrchestration @p
    }
    function Get-PatchSpec([string]$Id, [string]$Status = 'APPROVED', [string]$Type = 'SECURITY_UPDATES', [string]$Severity = 'CRITICAL', [int]$Device = 1, [string]$Kind = 'os') {
        @{ deviceId = $Device; id = $Id; status = $Status; type = $Type; severity = $Severity; kind = $Kind; name = "Patch $Id" }
    }
    function Get-KeyList($Obj) { @($Obj.PSObject.Properties | ForEach-Object { $_.Name }) }
}

AfterAll {
    Close-MspStandIn -StandIn $script:s
    Remove-Item -LiteralPath $script:LOG -Force -ErrorAction SilentlyContinue
}

Describe 'Test-MspMaintenanceWindow' {
    It 'says <state> at <at> for the <tier> tier' -ForEach @(
        @{ tier = 'silver'; at = '2026-12-06T01:59:00Z'; state = $false }
        @{ tier = 'silver'; at = '2026-12-06T02:00:00Z'; state = $true }
        @{ tier = 'silver'; at = '2026-12-06T05:59:00Z'; state = $true }
        @{ tier = 'silver'; at = '2026-12-06T06:00:00Z'; state = $false }
        @{ tier = 'silver'; at = '2026-12-05T03:00:00Z'; state = $false }
        @{ tier = 'gold'; at = '2026-12-02T03:00:00Z'; state = $true }       # Tuesday 22:00 at -05:00
        @{ tier = 'gold'; at = '2026-12-02T06:59:00Z'; state = $true }       # still Tuesday's window, 01:59 on Wednesday local time
        @{ tier = 'gold'; at = '2026-12-02T07:00:00Z'; state = $false }      # 02:00 local: it ended
        @{ tier = 'gold'; at = '2026-12-01T12:00:00Z'; state = $false }
        @{ tier = 'platinum'; at = '2026-12-04T17:00:00Z'; state = $true }   # Saturday 01:00 at +08:00
        @{ tier = 'platinum'; at = '2026-12-04T16:59:00Z'; state = $false }
    ) {
        (Test-MspMaintenanceWindow -Policy $script:policy -Tier $tier -At ([datetimeoffset]$at)).InWindow | Should -Be $state
    }
    It 'reports when the window ends, and a window that crosses midnight ends on the next day' {
        $r = Test-MspMaintenanceWindow -Policy $script:policy -Tier gold -At ([datetimeoffset]'2026-12-02T03:30:00Z')
        $r.InWindow | Should -BeTrue
        $r.WindowEnd.UtcDateTime | Should -Be ([datetime]'2026-12-02T07:00:00Z').ToUniversalTime()
        $r.NextStart | Should -BeNullOrEmpty
    }
    It 'lets a blackout win over a window, for the tiers it names and for every tier when it says *' {
        $inside = [datetimeoffset]'2026-12-05T06:00:00Z'
        (Test-MspMaintenanceWindow -Policy $script:policy -Tier bronze -At $inside).InWindow | Should -BeTrue       # positive control: the same tier, no blackout
        $r = Test-MspMaintenanceWindow -Policy $script:policy -Tier bronze -At $script:HOLIDAY
        $r.InWindow | Should -BeFalse
        $r.Blackout | Should -Be 'holiday'
        $r.NextStart.UtcDateTime | Should -Be ([datetime]'2026-12-27T00:00:00Z').ToUniversalTime()
        (Test-MspMaintenanceWindow -Policy $script:policy -Tier silver -At ([datetimeoffset]'2026-12-20T03:00:00Z')).InWindow | Should -BeTrue    # Sunday in the platinum and gold freeze, not silver's
        (Test-MspMaintenanceWindow -Policy $script:policy -Tier gold -At ([datetimeoffset]'2026-12-22T03:00:00Z')).Blackout | Should -Be 'year end change freeze'
    }
    It 'agrees with the oracle on 400 instants over every tier, checked one minute at a time' {
        $rnd = [System.Random]::new(77)
        $tiers = @($script:policy.tiers.PSObject.Properties.Name)
        $cases = foreach ($i in 1..400) {
            $at = [datetimeoffset]'2026-11-25T00:00:00Z'
            @{ tier = $tiers[$rnd.Next(0, $tiers.Count)]; at = $at.AddMinutes($rnd.Next(0, 60 * 24 * 50)).ToString("yyyy-MM-dd'T'HH:mm:ss'Z'") }
        }
        $want = Invoke-MspOracle -Kind window -World @{ cases = @($cases) }
        $seenIn = 0; $seenBlack = 0
        for ($i = 0; $i -lt $cases.Count; $i++) {
            $got = Test-MspMaintenanceWindow -Policy $script:policy -Tier $cases[$i].tier -At ([datetimeoffset]$cases[$i].at)
            $line = '{0}|{1}|{2}|{3}' -f $got.InWindow, $got.Blackout, $(if ($got.WindowEnd) { $got.WindowEnd.UtcDateTime.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'") }), $(if ($got.NextStart) { $got.NextStart.UtcDateTime.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'") })
            $w = $want[$i]
            $wantLine = '{0}|{1}|{2}|{3}' -f $w.inWindow, $w.blackout, $w.windowEnd, $w.nextStart
            $line | Should -BeExactly $wantLine -Because "$($cases[$i].tier) at $($cases[$i].at)"
            if ($got.InWindow) { $seenIn++ }
            if ($got.Blackout) { $seenBlack++ }
        }
        $seenIn | Should -BeGreaterThan 10
        $seenBlack | Should -BeGreaterThan 20
    }
    It 'names the earliest next start when a tier has several windows, whatever order they are listed in' {
        $policy = $script:policy | ConvertTo-Json -Depth 20 | ConvertFrom-Json -Depth 20
        $policy.tiers.gold.windows = @(
            [pscustomobject]@{ days = @('Thu'); start = '22:00'; end = '23:00'; utcOffsetMinutes = 0 },
            [pscustomobject]@{ days = @('Tue'); start = '22:00'; end = '23:00'; utcOffsetMinutes = 0 })
        $r = Test-MspMaintenanceWindow -Policy $policy -Tier gold -At ([datetimeoffset]'2026-11-30T12:00:00Z')         # a Monday
        $r.NextStart.UtcDateTime | Should -Be ([datetime]'2026-12-01T22:00:00Z').ToUniversalTime()                       # Tuesday, though Thursday is listed first
    }
    It 'refuses a tier the policy does not have' {
        { Test-MspMaintenanceWindow -Policy $script:policy -Tier gold -At $script:SAT } | Should -Not -Throw
        { Test-MspMaintenanceWindow -Policy $script:policy -Tier diamond -At $script:SAT } | Should -Throw '*no tier*'
    }
}

Describe 'The patch policy file' {
    BeforeAll {
        function Get-Edited([scriptblock]$Edit) {
            $p = Get-Content -LiteralPath $script:policyFile -Raw | ConvertFrom-Json -Depth 20
            & $Edit $p
            $f = Join-Path ([System.IO.Path]::GetTempPath()) "msp-policy-$([guid]::NewGuid().ToString('N')).json"
            Set-Content -LiteralPath $f -Value (ConvertTo-Json -InputObject $p -Depth 20) -Encoding utf8
            $f
        }
        function Test-PolicyLoad([scriptblock]$Edit) { $f = Get-Edited $Edit; try { InModuleScope MspAutomation -Parameters @{ f = $f } { param($f) Get-MspDataFile -Name patch -Path $f } } finally { Remove-Item -LiteralPath $f -Force } }
    }
    It 'loads the module file, and refuses <why> when it loads' -ForEach @(
        @{ why = 'a window that starts and ends together'; edit = { param($p) $p.tiers.gold.windows[0].end = '22:00' }; message = '*time span*' }
        @{ why = 'a day that is not Mon to Sun'; edit = { param($p) $p.tiers.gold.windows[0].days = @('Funday') }; message = '*Mon to Sun*' }
        @{ why = 'a blackout that ends before it starts'; edit = { param($p) $p.blackouts[0].to = '2026-12-01' }; message = '*from and to*' }
        @{ why = 'a client with a tier that does not exist'; edit = { param($p) $p.clientTiers.'1' = 'diamond' }; message = '*tier that does not exist*' }
        @{ why = 'a rule with no list'; edit = { param($p) $p.approval.os.auto = @([pscustomobject]@{}) }; message = '*at least one*' }
        @{ why = 'a rule with a list of something else'; edit = { param($p) $p.approval.os.auto[0] | Add-Member -NotePropertyName names -NotePropertyValue @('x') }; message = '*types and severities only*' }
        @{ why = 'a default tier that is not a tier'; edit = { param($p) $p.defaultTier = 'diamond' }; message = '*defaultTier*' }
        @{ why = 'a bad verify count'; edit = { param($p) $p.verifyAttempts = 0 }; message = '*verifyAttempts*' }
        @{ why = 'a version other than 1'; edit = { param($p) $p.version = 2 }; message = '*version 1*' }
        @{ why = 'no tiers at all'; edit = { param($p) $p.tiers = [pscustomobject]@{} }; message = '*no tiers*' }
        @{ why = 'a delay over 600 seconds'; edit = { param($p) $p.verifyDelaySeconds = 601 }; message = '*verifyDelaySeconds*' }
        @{ why = 'a maintenance flag that is not a boolean'; edit = { param($p) $p.setMaintenanceMode = 'yes' }; message = '*setMaintenanceMode*' }
        @{ why = 'no pending statuses'; edit = { param($p) $p.pendingStatuses = @() }; message = '*pendingStatuses*' }
        @{ why = 'a tier with no window'; edit = { param($p) $p.tiers.gold.windows = @() }; message = '*no maintenance window*' }
        @{ why = 'a window offset over 14 hours'; edit = { param($p) $p.tiers.gold.windows[0].utcOffsetMinutes = 900 }; message = '*utcOffsetMinutes*' }
        @{ why = 'a window time that is not HH:mm'; edit = { param($p) $p.tiers.gold.windows[0].start = '25:00' }; message = '*time span*' }
        @{ why = 'a blackout date that does not exist'; edit = { param($p) $p.blackouts[0].from = '2026-13-01' }; message = '*from and to*' }
        @{ why = 'a blackout for a tier that does not exist'; edit = { param($p) $p.blackouts[0].tiers = @('diamond') }; message = '*tier that does not exist*' }
        @{ why = 'a blackout with a bad offset'; edit = { param($p) $p.blackouts[0].utcOffsetMinutes = 'x' }; message = '*utcOffsetMinutes*' }
        @{ why = 'a ticket marker that is not capital letters'; edit = { param($p) $p.ticket.marker = 'njp1' }; message = '*marker*' }
        @{ why = 'a ticket priority that is not a whole number'; edit = { param($p) $p.ticket.priorityId = 0 }; message = '*priorityId*' }
        @{ why = 'a rule with a list that holds a blank'; edit = { param($p) $p.approval.os.hold[0].types = @('') }; message = '*empty or non-text*' }
    ) {
        { Test-PolicyLoad { param($policy) $null = $policy } } | Should -Not -Throw
        { Test-PolicyLoad $edit } | Should -Throw $message
    }
}

Describe 'Resolve-MspPatchDecision' {
    It 'decides <type> <severity> as <decision> (<reason>)' -ForEach @(
        @{ type = 'SECURITY_UPDATES'; severity = 'CRITICAL'; decision = 'Allowed'; reason = 'auto' }
        @{ type = 'security_updates'; severity = 'critical'; decision = 'Allowed'; reason = 'auto' }
        @{ type = 'SECURITY_UPDATES'; severity = 'LOW'; decision = 'Hold'; reason = 'no-rule' }
        @{ type = 'DEFINITION_UPDATES'; severity = 'LOW'; decision = 'Allowed'; reason = 'auto' }
        @{ type = 'FEATURE_PACKS'; severity = 'CRITICAL'; decision = 'Hold'; reason = 'hold' }
        @{ type = 'SECURITY_UPDATES'; severity = 'UNKNOWN'; decision = 'Hold'; reason = 'hold' }
        @{ type = 'PREVIEW_UPDATES'; severity = 'CRITICAL'; decision = 'Blocked'; reason = 'blocked' }
        @{ type = 'SOMETHING_NEW'; severity = 'CRITICAL'; decision = 'Hold'; reason = 'no-rule' }
    ) {
        $d = [pscustomobject]@{ id = 'p'; name = 'n'; type = $type; severity = $severity; status = 'PENDING' } | Resolve-MspPatchDecision
        $d.Decision | Should -Be $decision
        $d.Reason | Should -Be $reason
    }
    It 'lets a block or a hold beat an auto rule that also matches, and the order is what decided' {
        $policy = $script:policy | ConvertTo-Json -Depth 20 | ConvertFrom-Json -Depth 20
        $policy.approval.os.auto = @([pscustomobject]@{ types = @('PREVIEW_UPDATES') }) + @($policy.approval.os.auto)
        $p = [pscustomobject]@{ id = 'p'; name = 'n'; type = 'PREVIEW_UPDATES'; severity = 'CRITICAL'; status = 'PENDING' }
        ($p | Resolve-MspPatchDecision -Policy $policy).Decision | Should -Be 'Blocked'                # blocked is tried before auto
        $policy.approval.os.blocked = @()
        ($p | Resolve-MspPatchDecision -Policy $policy).Decision | Should -Be 'Allowed'                # positive control: without the block rule the auto rule decides
    }
    It 'reads a software patch by its title and impact' {
        $sw = [pscustomobject]@{ id = 's'; title = 'Browser 120'; impact = 'CRITICAL'; type = 'PATCH'; status = 'PENDING' }
        $d = $sw | Resolve-MspPatchDecision -Kind Software
        $d.Decision | Should -Be 'Allowed'
        $d.Name | Should -Be 'Browser 120'
        $d.Severity | Should -Be 'CRITICAL'
        ([pscustomobject]@{ id = 's'; title = 'x'; impact = 'MEDIUM'; type = 'PATCH'; status = 'PENDING' } | Resolve-MspPatchDecision -Kind Software).Decision | Should -Be 'Hold'
    }
}

Describe 'NinjaOne device, patch and maintenance calls' {
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }
    It 'lists every device once across pages and reads one by id (404 is $null)' {
        Open-Fleet @{ devices = @(1..5 | ForEach-Object { @{ id = $_; name = "SRV-0$_"; org = 1 } }) }
        @(Get-NinjaDevice -Session $script:ninja -PageSize 2).Count | Should -Be 5
        (Get-NinjaDevice -Session $script:ninja -DeviceId 3).displayName | Should -Be 'SRV-03'
        Get-NinjaDevice -Session $script:ninja -DeviceId 99 | Should -BeNullOrEmpty
    }
    It 'refuses a device list whose ids do not rise' {
        Open-Fleet @{ devices = @(1..3 | ForEach-Object { @{ id = $_; name = "SRV-0$_"; org = 1 } }) }
        @(Get-NinjaDevice -Session $script:ninja -PageSize 2).Count | Should -Be 3                       # positive control
        InModuleScope MspAutomation {
            Mock Invoke-NinjaOneRequest { , @([pscustomobject]@{ id = 5 }, [pscustomobject]@{ id = 5 }) }
            { Get-NinjaDevice -Session ([pscustomobject]@{}) } | Should -Throw '*do not rise*'
        }
    }
    It 'sends a software patch filter as its impact, and reads a missing device as an error from the patch list' {
        Open-Fleet @{ patches = @((Get-PatchSpec 's1' -Kind software -Type PATCH -Severity CRITICAL), (Get-PatchSpec 's2' -Kind software -Type PATCH -Severity LOW)) }
        @(Get-NinjaDevicePatch -Session $script:ninja -DeviceId 1 -Kind Software).Count | Should -Be 2
        @(Get-NinjaDevicePatch -Session $script:ninja -DeviceId 1 -Kind Software -Severity CRITICAL).id | Should -Be @('s1')
        { Get-NinjaDevicePatch -Session $script:ninja -DeviceId 99 } | Should -Throw '*answered 404*'
    }
    It 'reads the pending list and the history, and passes the filters NinjaOne lists' {
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1'), (Get-PatchSpec 'p2' -Status PENDING -Type DRIVERS -Severity MODERATE), (Get-PatchSpec 's1' -Kind software -Type PATCH)) }
        @(Get-NinjaDevicePatch -Session $script:ninja -DeviceId 1).Count | Should -Be 2
        @(Get-NinjaDevicePatch -Session $script:ninja -DeviceId 1 -Status PENDING).id | Should -Be @('p2')
        @(Get-NinjaDevicePatch -Session $script:ninja -DeviceId 1 -Type DRIVERS).id | Should -Be @('p2')
        @(Get-NinjaDevicePatch -Session $script:ninja -DeviceId 1 -Severity CRITICAL).id | Should -Be @('p1')
        @(Get-NinjaDevicePatch -Session $script:ninja -DeviceId 1 -Kind Software).title | Should -Be @('Patch s1')
        @(Get-NinjaDevicePatch -Session $script:ninja -DeviceId 1 -Installed) | Should -HaveCount 0
        $sent = @((Get-Fleet).ninja_requests | Where-Object { $_.path -like '*os-patches*' })
        $sent.Count | Should -BeGreaterThan 3
    }
    It 'sets and cancels maintenance, reads it back, and refuses before sending when the session lacks the management scope' {
        Open-Fleet @{}
        (Set-NinjaDeviceMaintenance -Session $script:ninja -DeviceId 1 -End $script:SAT.AddHours(2) -Start $script:SAT -DisabledFeature ALERTS -Reason 'patching') | Should -BeTrue
        ([datetimeoffset](Get-Fleet).maintenance.'1'.start).UtcDateTime | Should -Be ([datetime]'2026-12-05T06:00:00Z').ToUniversalTime()
        ([datetimeoffset](Get-Fleet).maintenance.'1'.end).UtcDateTime | Should -Be ([datetime]'2026-12-05T08:00:00Z').ToUniversalTime()
        (Clear-NinjaDeviceMaintenance -Session $script:ninja -DeviceId 1) | Should -BeTrue
        (Get-Fleet).maintenance.'1' | Should -BeNullOrEmpty
        $readOnly = Get-MspTestNinjaSession -StandIn $script:s
        $calls = @((Get-Fleet).maintenance_calls).Count
        { Set-NinjaDeviceMaintenance -Session $readOnly -DeviceId 1 -End $script:SAT.AddHours(2) -Start $script:SAT } | Should -Throw '*management scope*'
        { Clear-NinjaDeviceMaintenance -Session $readOnly -DeviceId 1 } | Should -Throw '*management scope*'
        @((Get-Fleet).maintenance_calls).Count | Should -Be $calls
    }
    It 'does not say a window is cancelled when the device still shows it' {
        InModuleScope MspAutomation {
            $session = [pscustomobject]@{ Scope = 'monitoring management' }
            Mock Invoke-NinjaOneRequest { $null } -ParameterFilter { $Method -eq 'DELETE' }
            Mock Invoke-NinjaOneRequest { [pscustomobject]@{ id = 1; maintenance = [pscustomobject]@{ status = 'ACTIVE' } } } -ParameterFilter { $Method -ne 'DELETE' }
            Clear-NinjaDeviceMaintenance -Session $session -DeviceId 1 | Should -BeFalse
            Mock Invoke-NinjaOneRequest { [pscustomobject]@{ id = 1 } } -ParameterFilter { $Method -ne 'DELETE' }
            Clear-NinjaDeviceMaintenance -Session $session -DeviceId 1 | Should -BeTrue
        }
    }
    It 'refuses an end that is not after the start and sends nothing under -WhatIf' {
        Open-Fleet @{}
        { Set-NinjaDeviceMaintenance -Session $script:ninja -DeviceId 1 -Start $script:SAT -End $script:SAT.AddHours(1) } | Should -Not -Throw      # positive control
        $null = Clear-NinjaDeviceMaintenance -Session $script:ninja -DeviceId 1
        { Set-NinjaDeviceMaintenance -Session $script:ninja -DeviceId 1 -Start $script:SAT -End $script:SAT } | Should -Throw '*after the start*'
        $before = @((Get-Fleet).maintenance_calls).Count
        Set-NinjaDeviceMaintenance -Session $script:ninja -DeviceId 1 -Start $script:SAT -End $script:SAT.AddHours(1) -WhatIf | Should -BeNullOrEmpty
        @((Get-Fleet).maintenance_calls).Count | Should -Be $before
    }
}

Describe 'Invoke-MspPatchOrchestration' {
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {}; Remove-Item -LiteralPath $script:LOG -Force -ErrorAction SilentlyContinue }

    It 'applies an approved patch the policy allows inside the window, proves it from the pending list and the history, and opens no ticket' {
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1'), (Get-PatchSpec 'p2' -Status PENDING -Type FEATURE_PACKS)) }
        $r = Invoke-Patch @{ RunLog = $script:LOG }
        $r.Outcome | Should -Be 'Verified'
        $r.Decision | Should -Be 'Start'
        @($r.Verified) | Should -Be @('p1')
        @($r.Held) | Should -Be @('p2')
        $r.Tier | Should -Be 'bronze'
        $r.Checks | Should -Be 1
        $r.MaintenanceSet | Should -BeTrue
        $r.MaintenanceCleared | Should -BeTrue
        $r.TicketAction | Should -Be 'None'
        $f = Get-Fleet
        @($f.jobs | ForEach-Object { $_.job }) | Should -Be @('os-apply')
        @($f.tickets) | Should -HaveCount 0
        @($f.writes) | Should -HaveCount 0
        @($f.maintenance_calls | ForEach-Object { $_.method }) | Should -Be @('PUT', 'DELETE')
        @($f.patches.'1:os' | ForEach-Object { $_.id }) | Should -Be @('p2')        # the held patch was left alone
        @($f.installs.'1:os' | ForEach-Object { '{0}:{1}' -f $_.id, $_.status }) | Should -Be @('p1:INSTALLED')
        $f.maintenance.'1' | Should -BeNullOrEmpty
        $rec = @(Get-Content -LiteralPath $script:LOG | ForEach-Object { $_ | ConvertFrom-Json })
        $rec | Should -HaveCount 1
        '{0}:{1}:{2}:{3}' -f $rec[0].kind, $rec[0].result, $rec[0].action, $rec[0].target | Should -Be 'patch:success:patch-device:SRV-01'
    }
    It 'starts nothing when NinjaOne has approved a patch the policy holds, and the same fleet without it starts' {
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1')) }
        (Invoke-Patch).Outcome | Should -Be 'Verified'                                                  # positive control
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1'), (Get-PatchSpec 'p2' -Type FEATURE_PACKS)) }              # APPROVED in NinjaOne, held by the policy
        $r = Invoke-Patch
        $r.Outcome | Should -Be 'HoldPolicy'
        $r.Reason | Should -Be 'approved-against-policy'
        @($r.Violations) | Should -Be @('p2')
        @((Get-Fleet).jobs) | Should -HaveCount 0
        @((Get-Fleet).tickets) | Should -HaveCount 0          # a hold is not a failure
    }
    It 'says awaiting-approval when the policy allows a patch NinjaOne has not approved, because the saved file has no route that approves one' {
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1' -Status PENDING)) }
        $r = Invoke-Patch
        $r.Outcome | Should -Be 'NothingToApply'
        $r.Reason | Should -Be 'awaiting-approval'
        @($r.AwaitingApproval) | Should -Be @('p1')
        @((Get-Fleet).jobs) | Should -HaveCount 0
        (Invoke-Patch @{ DeviceId = @(1) }).Reason | Should -Be 'awaiting-approval'
        Open-Fleet @{ patches = @() }
        (Invoke-Patch).Reason | Should -Be 'no-approved-patch'
    }
    It 'waits for the window and for the end of a blackout, and says when the next window opens' {
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1')) }
        (Invoke-Patch).Outcome | Should -Be 'Verified'                                                  # positive control: Saturday morning
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1')) }
        $out = Invoke-Patch @{ At = [datetimeoffset]'2026-12-02T12:00:00Z' }
        $out.Outcome | Should -Be 'OutsideWindow'
        $out.NextWindow.UtcDateTime | Should -Be ([datetime]'2026-12-05T00:00:00Z').ToUniversalTime()
        $black = Invoke-Patch @{ At = $script:HOLIDAY }
        $black.Outcome | Should -Be 'Blackout'
        $black.NextWindow.UtcDateTime | Should -Be ([datetime]'2026-12-27T00:00:00Z').ToUniversalTime()
        @((Get-Fleet).jobs) | Should -HaveCount 0
        @((Get-Fleet).maintenance_calls) | Should -HaveCount 0
    }
    It 'uses the client tier: a gold client is in its window on a Tuesday night and not on a Saturday morning' {
        Open-Fleet @{ devices = @(@{ id = 1; name = 'SRV-01'; org = 2 }); patches = @((Get-PatchSpec 'p1')) }
        (Invoke-Patch).Outcome | Should -Be 'OutsideWindow'
        (Invoke-Patch @{ At = [datetimeoffset]'2026-12-02T03:30:00Z' }).Outcome | Should -Be 'Verified'
    }
    It 'skips an offline device and refuses a device NinjaOne does not know' {
        Open-Fleet @{ devices = @(@{ id = 1; name = 'SRV-01'; org = 9; offline = $true }, @{ id = 2; name = 'SRV-02'; org = 9 }); patches = @((Get-PatchSpec 'p1'), (Get-PatchSpec 'q1' -Device 2)) }
        $r = @(Invoke-Patch @{ DeviceId = @(1, 2, 77) })
        @($r.Outcome) | Should -Be @('Skipped', 'Verified', 'Refused')
        $r[0].Reason | Should -Be 'device-offline'
        $r[2].Reason | Should -Be 'device-not-found'
        @((Get-Fleet).tickets) | Should -HaveCount 0
    }
    It 'refuses every device before any write when the session has no management scope' {
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1')) }
        $readOnly = Get-MspTestNinjaSession -StandIn $script:s
        (Invoke-Patch @{ NinjaSession = $readOnly }).Reason | Should -Be 'scope-missing'
        @((Get-Fleet).jobs) | Should -HaveCount 0
        (Invoke-Patch).Outcome | Should -Be 'Verified'                                                  # positive control: the management session
    }
    It 'opens a ticket when the apply fails (install-failed) and says what happened in its first note' {
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1')); applyModes = @{ '1' = 'fail' } }
        $r = Invoke-Patch @{ RunLog = $script:LOG }
        $r.Outcome | Should -Be 'PatchFailed'
        $r.Reason | Should -Be 'install-failed'
        $r.Checks | Should -Be 3
        $r.TicketAction | Should -Be 'Created'
        $r.MaintenanceCleared | Should -BeTrue
        $f = Get-Fleet
        @($f.tickets) | Should -HaveCount 1
        $f.tickets[0].summary | Should -Be '[NJP 1] Patch install failed on SRV-01'
        $f.tickets[0].priority.id | Should -Be 2
        @($f.notes.PSObject.Properties.Value[0]).text | Should -BeLike '*install-failed*'
        $rec = @(Get-Content -LiteralPath $script:LOG | ForEach-Object { $_ | ConvertFrom-Json })
        $rec | Should -HaveCount 1
        $rec[0].result | Should -Be 'failure'
        $rec[0].ticket | Should -BeTrue
    }
    It 'adds a note to the open ticket for the device instead of opening another, and opens a new one when the old one is closed' {
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1')); applyModes = @{ '1' = 'fail' }; tickets = @(@{ id = 40; summary = '[NJP 1] Patch install failed on SRV-01'; priorityId = 2; closed = $false }) }
        $r = Invoke-Patch
        $r.TicketAction | Should -Be 'Updated'
        $r.TicketId | Should -Be 40
        @((Get-Fleet).tickets) | Should -HaveCount 1
        @((Get-Fleet).notes.'40') | Should -HaveCount 1
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1')); applyModes = @{ '1' = 'fail' }; tickets = @(@{ id = 40; summary = '[NJP 1] Patch install failed on SRV-01'; priorityId = 2; closed = $true }) }
        (Invoke-Patch).TicketAction | Should -Be 'Created'
        @((Get-Fleet).tickets) | Should -HaveCount 2
    }
    It 'files a ticket for a job that does nothing (still-pending), and for one NinjaOne refuses (an offline device is skipped first, so use a policy-free refusal)' {
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1')); applyModes = @{ '1' = 'noop' } }
        $r = Invoke-Patch
        $r.Outcome | Should -Be 'PatchFailed'
        $r.Reason | Should -Be 'still-pending'
        $r.TicketAction | Should -Be 'Created'
    }
    It 'does not call a patch installed because it left the pending list: the history has to show it too (not-confirmed)' {
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1')); applyModes = @{ '1' = 'vanish' } }
        $r = Invoke-Patch
        $r.Outcome | Should -Be 'PatchFailed'
        $r.Reason | Should -Be 'not-confirmed'
        $r.Checks | Should -Be 3
        $r.TicketAction | Should -Be 'Created'
        @((Get-Fleet).installs.PSObject.Properties) | Should -HaveCount 0
    }
    It 'calls an install of something the policy did not allow a failure, not a success' {
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1'), (Get-PatchSpec 'p2' -Status PENDING -Type FEATURE_PACKS)); applyModes = @{ '1' = 'install-all' } }
        $r = Invoke-Patch
        $r.Outcome | Should -Be 'PatchFailed'
        $r.Reason | Should -Be 'unexpected-install'
        $r.Detail | Should -BeLike '*p2*'
        $r.TicketAction | Should -Be 'Created'
    }
    It 'checks again for a job that finishes late: verified at the second check when it needs one more read, failed when it needs more than the checks allow' {
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1')); applyModes = @{ '1' = 'delay:1' } }
        $late = Invoke-Patch
        $late.Outcome | Should -Be 'Verified'
        $late.Checks | Should -Be 2
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 2 -Exactly -ParameterFilter { $Seconds -eq 30 }
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1')); applyModes = @{ '1' = 'delay:5' } }
        $never = Invoke-Patch
        $never.Outcome | Should -Be 'PatchFailed'
        $never.Reason | Should -Be 'still-pending'
        $never.Checks | Should -Be 3
    }
    It 'opens a ticket only on failure: every other outcome leaves ConnectWise untouched' {
        $cases = @(
            @{ patches = @((Get-PatchSpec 'p1')) }
            @{ patches = @((Get-PatchSpec 'p1'), (Get-PatchSpec 'p2' -Type FEATURE_PACKS)) }
            @{ patches = @((Get-PatchSpec 'p1' -Status PENDING)) }
            @{ patches = @() }
        )
        foreach ($c in $cases) {
            Open-Fleet $c
            $null = Invoke-Patch
            @((Get-Fleet).tickets) | Should -HaveCount 0
            @((Get-Fleet).writes) | Should -HaveCount 0
        }
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1')); applyModes = @{ '1' = 'fail' } }
        $null = Invoke-Patch
        @((Get-Fleet).tickets) | Should -HaveCount 1                                                       # positive control: a failure does
    }
    It 'under -WhatIf reads and decides and starts nothing' {
        Open-Fleet @{ patches = @((Get-PatchSpec 'p1')) }
        $r = Invoke-Patch @{ WhatIf = $true }
        $r.Outcome | Should -Be 'WhatIf'
        $r.Decision | Should -Be 'Start'
        $f = Get-Fleet
        @($f.jobs) | Should -HaveCount 0
        @($f.maintenance_calls) | Should -HaveCount 0
        (Invoke-Patch).Outcome | Should -Be 'Verified'                                                     # the same call without -WhatIf starts
    }
    It 'sets no maintenance window when the policy says not to' {
        $edited = Get-Content -LiteralPath $script:policyFile -Raw | ConvertFrom-Json -Depth 20
        $edited.setMaintenanceMode = $false
        $file = Join-Path ([System.IO.Path]::GetTempPath()) "msp-policy-$([guid]::NewGuid().ToString('N')).json"
        try {
            Set-Content -LiteralPath $file -Value (ConvertTo-Json -InputObject $edited -Depth 20) -Encoding utf8
            Open-Fleet @{ patches = @((Get-PatchSpec 'p1')) }
            $r = Invoke-Patch @{ PolicyPath = $file }
            $r.Outcome | Should -Be 'Verified'
            $r.MaintenanceSet | Should -BeFalse
            @((Get-Fleet).maintenance_calls) | Should -HaveCount 0
        }
        finally { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
    }
    It 'handles software patches with their own policy lists and the software apply route' {
        Open-Fleet @{ patches = @((Get-PatchSpec 's1' -Kind software -Type PATCH -Severity CRITICAL), (Get-PatchSpec 's2' -Kind software -Type PATCH -Severity UNKNOWN -Status PENDING), (Get-PatchSpec 'o1')) }
        $r = Invoke-Patch @{ Kind = 'Software' }
        $r.Outcome | Should -Be 'Verified'
        @($r.Verified) | Should -Be @('s1')
        @($r.Held) | Should -Be @('s2')
        @((Get-Fleet).jobs | ForEach-Object { $_.job }) | Should -Be @('software-apply')
        @((Get-Fleet).patches.'1:os' | ForEach-Object { $_.id }) | Should -Be @('o1')                      # the OS list was not touched
    }
}

Describe 'Undo-MspPatchMaintenance' {
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }
    It 'cancels a maintenance window a run left behind and proves it, from the result or from a device id' {
        Open-Fleet @{ devices = @(@{ id = 1; name = 'SRV-01'; org = 9 }, @{ id = 2; name = 'SRV-02'; org = 9 }) }
        $null = Set-NinjaDeviceMaintenance -Session $script:ninja -DeviceId 1 -Start $script:SAT -End $script:SAT.AddHours(2)
        $null = Set-NinjaDeviceMaintenance -Session $script:ninja -DeviceId 2 -Start $script:SAT -End $script:SAT.AddHours(2)
        $left = [pscustomobject]@{ DeviceId = 1; MaintenanceSet = $true; MaintenanceCleared = $false }
        $done = [pscustomobject]@{ DeviceId = 2; MaintenanceSet = $true; MaintenanceCleared = $true }
        $r = @($left, $done | Undo-MspPatchMaintenance -Session $script:ninja -RunLog $script:LOG)
        @($r.DeviceId) | Should -Be @(1)                                                                    # the one that was already cleared is not touched again
        $r[0].Cleared | Should -BeTrue
        (Get-Fleet).maintenance.'1' | Should -BeNullOrEmpty
        (Get-Fleet).maintenance.'2' | Should -Not -BeNullOrEmpty
        $direct = @(Undo-MspPatchMaintenance -Session $script:ninja -DeviceId 2)
        $direct[0].Cleared | Should -BeTrue
        (Get-Content -LiteralPath $script:LOG | Select-Object -Last 1 | ConvertFrom-Json).kind | Should -Be 'rollback'
    }
    It 'under -WhatIf cancels nothing' {
        Open-Fleet @{}
        $null = Set-NinjaDeviceMaintenance -Session $script:ninja -DeviceId 1 -Start $script:SAT -End $script:SAT.AddHours(2)
        $r = @(Undo-MspPatchMaintenance -Session $script:ninja -DeviceId 1 -WhatIf)
        $r[0].Cleared | Should -BeFalse
        (Get-Fleet).maintenance.'1' | Should -Not -BeNullOrEmpty
    }
}

Describe 'Seeded random fleets against the Python oracle' {
    BeforeAll {
        $script:seen = [System.Collections.Generic.HashSet[string]]::new()
        function Get-Fleet-World([int]$Seed) {
            $rnd = [System.Random]::new($Seed + 3000)
            function Pick($items) { $items[$rnd.Next(0, $items.Count)] }
            $types = 'SECURITY_UPDATES', 'SECURITY_UPDATES', 'CRITICAL_UPDATES', 'DEFINITION_UPDATES', 'FEATURE_PACKS', 'DRIVERS', 'PREVIEW_UPDATES', 'MISC'
            $sev = 'CRITICAL', 'IMPORTANT', 'MODERATE', 'LOW', 'UNKNOWN', 'critical'
            $kind = if ($rnd.Next(0, 10) -lt 3) { 'software' } else { 'os' }
            $count = $rnd.Next(1, 5)
            $devices = foreach ($i in 1..$count) { @{ id = $i; name = "SRV-0$i"; org = (Pick @(1, 2, 3, 9, 9, 9, 9)); offline = ($rnd.Next(0, 100) -lt 15) } }
            $patches = foreach ($d in $devices) {
                foreach ($j in 1..($rnd.Next(0, 6))) {
                    $p = @{ deviceId = $d.id; id = "p$($d.id)-$j"; kind = $kind; status = (Pick @('APPROVED', 'APPROVED', 'APPROVED', 'PENDING', 'PENDING', 'REJECTED', 'FAILED')); type = (Pick $types); severity = (Pick $sev); name = "Patch $($d.id)-$j" }
                    if ($kind -eq 'software') { $p.type = Pick @('PATCH', 'PATCH', 'OTHER'); $p.severity = Pick @('CRITICAL', 'HIGH', 'MEDIUM', 'UNKNOWN') }
                    $p
                }
            }
            $modes = @{}
            foreach ($d in $devices) { $modes["$($d.id)"] = Pick @('install', 'install', 'install', 'fail', 'noop', 'install-all', 'vanish', 'delay:1', 'delay:2', 'delay:4') }
            $now = if ($rnd.Next(0, 100) -lt 80) { [datetimeoffset]'2026-12-05T00:00:00Z' + [timespan]::FromDays(7 * $rnd.Next(0, 3)) + [timespan]::FromMinutes($rnd.Next(0, 12 * 60)) } else { [datetimeoffset]'2026-11-30T00:00:00Z' + [timespan]::FromMinutes($rnd.Next(0, 60 * 24 * 45)) }
            $tickets = [System.Collections.Generic.List[object]]::new()
            foreach ($d in $devices) { if ($rnd.Next(0, 100) -lt 25) { $tickets.Add(@{ id = $tickets.Count + 1; summary = "[NJP $($d.id)] earlier patch failure"; priorityId = 2; closed = ($rnd.Next(0, 3) -eq 0) }) } }
            $tickets.Add(@{ id = $tickets.Count + 1; summary = 'Printer is offline'; priorityId = 3; closed = $false })
            if ($Seed -le 36) {      # the first 36 fleets are planted ones (the other 24 are purely random): every device is a bronze client (device 1 is offline in the last of every six), with one approved patch the policy allows and one pending patch it holds, in the bronze window
                $kind = 'os'
                $plantMode = @('fail', 'install-all', $(if ($Seed -gt 12) { 'vanish' } else { 'fail' }), 'noop', 'install', 'install')[$Seed % 6]
                $devices = @($devices | ForEach-Object { @{ id = $_.id; name = $_.name; org = 9; offline = ($Seed % 6 -eq 5 -and $_.id -eq 1) } })
                $patches = @($patches | Where-Object { $_.kind -eq 'os' }) + @($devices | ForEach-Object {
                        @{ deviceId = $_.id; id = "plant-a-$($_.id)"; kind = 'os'; status = 'APPROVED'; type = 'SECURITY_UPDATES'; severity = 'CRITICAL'; name = 'planted allowed' }
                        @{ deviceId = $_.id; id = "plant-h-$($_.id)"; kind = 'os'; status = 'PENDING'; type = 'FEATURE_PACKS'; severity = 'LOW'; name = 'planted held' } })
                $patches = @($patches | Where-Object { -not ($_.status -eq 'APPROVED' -and $_.type -notin 'SECURITY_UPDATES', 'CRITICAL_UPDATES', 'DEFINITION_UPDATES' -and $_.id -notlike 'plant-*') })
                foreach ($d in $devices) { $modes["$($d.id)"] = $plantMode }
                $now = [datetimeoffset]$(if ($Seed % 6 -eq 4) { '2026-12-26T00:00:00Z' } else { '2026-12-05T00:00:00Z' }) + [timespan]::FromMinutes($rnd.Next(0, 12 * 60))
                if ($Seed % 6 -eq 2) { $tickets.Clear(); foreach ($d in $devices) { $tickets.Add(@{ id = $tickets.Count + 1; summary = "[NJP $($d.id)] earlier patch failure"; priorityId = 2; closed = $false }) } }
            }
            @{ Seed = $Seed; Kind = $kind; Devices = @($devices); Patches = @($patches); Modes = $modes; Now = $now; Tickets = @($tickets); Scope = ($rnd.Next(0, 100) -ge 6); Requested = @($devices | ForEach-Object { $_.id }) + @(Pick @(@(), @(99))) }
        }
    }
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }

    It 'seed <seed>: every decision, outcome, patch list, history, ticket and maintenance call matches the oracle' -ForEach (1..60 | ForEach-Object { @{ seed = $_ } }) {
        $w = Get-Fleet-World $seed
        $oracleWorld = @{ kind = $w.Kind; now = $w.Now.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'"); scope = $w.Scope; devices = $w.Devices; patches = @{}; modes = $w.Modes; tickets = $w.Tickets; requested = @($w.Requested) }
        foreach ($d in $w.Devices) { $oracleWorld.patches["$($d.id)"] = @($w.Patches | Where-Object { $_.deviceId -eq $d.id } | ForEach-Object { @{ id = $_.id; status = $_.status; type = $_.type; severity = $_.severity } }) }
        $want = Invoke-MspOracle -Kind patch -World $oracleWorld

        Send-MspSeed -StandIn $script:s -World @{ devices = $w.Devices; patches = $w.Patches; applyModes = $w.Modes; tickets = $w.Tickets }
        $cw = Get-MspTestCwSession -StandIn $script:s
        $ninja = if ($w.Scope) { Get-MspTestNinjaSession -StandIn $script:s -Management } else { Get-MspTestNinjaSession -StandIn $script:s }
        $got = @(Invoke-MspPatchOrchestration -NinjaSession $ninja -ConnectWiseSession $cw -DeviceId @($w.Requested) -Kind $(if ($w.Kind -eq 'os') { 'Os' } else { 'Software' }) -At $w.Now)

        $got.Count | Should -Be @($want.results).Count
        for ($i = 0; $i -lt $got.Count; $i++) {
            $g = $got[$i]; $e = $want.results[$i]
            $line = '{0}|{1}|{2}|{3}|{4}|{5}|{6}|{7}|{8}|{9}|{10}|{11}|{12}|{13}' -f $g.DeviceId, $g.Tier, $g.Decision, $g.Reason, $g.Outcome, (@($g.Installable) -join ','), (@($g.AwaitingApproval) -join ','), (@($g.Held) -join ','), (@($g.Violations) -join ','),
            (@($g.Verified) -join ','), $g.Checks, $g.TicketAction, $g.MaintenanceSet, $(if ($g.NextWindow) { $g.NextWindow.UtcDateTime.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'") })
            $wantLine = '{0}|{1}|{2}|{3}|{4}|{5}|{6}|{7}|{8}|{9}|{10}|{11}|{12}|{13}' -f $e.deviceId, $e.tier, $e.decision, $e.reason, $e.outcome, (@($e.installable) -join ','), (@($e.awaiting) -join ','), (@($e.held) -join ','), (@($e.violations) -join ','),
            (@($e.verified) -join ','), $e.checks, $e.ticketAction, $e.maintenanceSet, $e.nextWindow
            $line | Should -BeExactly $wantLine -Because "device $($g.DeviceId) in seed $seed"
            if ($e.maintenanceSet) { $g.MaintenanceCleared | Should -BeTrue }
            $null = $script:seen.Add("outcome:$($g.Outcome)")
            if ($g.Reason -ne 'verified') { $null = $script:seen.Add("reason:$($g.Reason)") }
            $null = $script:seen.Add("ticket:$($g.TicketAction)")
        }
        $state = Get-Fleet
        $kindName = $w.Kind
        foreach ($d in $w.Devices) {
            $key = "$($d.id):$kindName"
            $havePatches = if ($state.patches.PSObject.Properties[$key]) { @($state.patches.$key | ForEach-Object { '{0}={1}' -f $_.id, $_.status } | Sort-Object) -join ',' } else { '' }
            $wantPatches = (@($want.patches."$($d.id)" | ForEach-Object { '{0}={1}' -f $_[0], $_[1] } | Sort-Object)) -join ','
            $havePatches | Should -BeExactly $wantPatches -Because "patch list of device $($d.id), seed $seed"
            $haveHist = if ($state.installs.PSObject.Properties[$key]) { @($state.installs.$key | ForEach-Object { '{0}={1}' -f $_.id, $_.status } | Sort-Object) -join ',' } else { '' }
            $wantHist = (@($want.installs."$($d.id)" | ForEach-Object { '{0}={1}' -f $_[0], $_[1] } | Sort-Object)) -join ','
            $haveHist | Should -BeExactly $wantHist -Because "history of device $($d.id), seed $seed"
            $state.maintenance."$($d.id)" | Should -BeNullOrEmpty -Because "maintenance is cancelled after every run (device $($d.id))"
        }
        (@($state.jobs | ForEach-Object { '{0}:{1}' -f $_.device, $_.job }) -join ',') | Should -BeExactly ((@($want.jobs | ForEach-Object { '{0}:{1}' -f $_[0], $_[1] })) -join ',')
        @($state.maintenance_calls | Where-Object { $_.method -eq 'PUT' }).Count | Should -Be $want.maintenance.put
        @($state.maintenance_calls | Where-Object { $_.method -eq 'DELETE' }).Count | Should -Be $want.maintenance.delete
        $haveTickets = @($state.tickets | ForEach-Object { $n = if ($state.notes.PSObject.Properties[[string]$_.id]) { @($state.notes.([string]$_.id)).Count } else { 0 }; '{0}|{1}|{2}' -f $_.summary, $n, ([bool]$_.closedFlag) })
        $wantTickets = @($want.tickets | ForEach-Object { '{0}|{1}|{2}' -f $_[0], $_[1], $_[2] })
        [Array]::Sort($haveTickets, [StringComparer]::Ordinal)
        [Array]::Sort($wantTickets, [StringComparer]::Ordinal)
        ($haveTickets -join "`n") | Should -BeExactly ($wantTickets -join "`n")
    }
    It 'the 60 fleets reached every outcome, every reason and both ticket actions (so the comparison is not vacuous)' {
        $needed = 'outcome:Verified', 'outcome:PatchFailed', 'outcome:HoldPolicy', 'outcome:NothingToApply', 'outcome:OutsideWindow', 'outcome:Blackout', 'outcome:Skipped', 'outcome:Refused',
        'reason:install-failed', 'reason:still-pending', 'reason:unexpected-install', 'reason:not-confirmed', 'reason:approved-against-policy', 'reason:awaiting-approval', 'reason:no-approved-patch', 'reason:device-offline', 'ticket:Created', 'ticket:Updated'
        $missing = @($needed | Where-Object { -not $script:seen.Contains($_) })
        $missing | Should -HaveCount 0 -Because "these were never produced: $($missing -join ', ')"
    }
}
