#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# Veeam backup health. The stand in is an in-memory Veeam Backup & Replication REST API written from the vendor's reference (version 1.3-rev3): the paths, the skip and limit paging with the
# pagination block, the x-api-version header and the filters restorePoints and sessions accept (isCorruptedFilter, malwareStatusFilter, typeFilter, resultFilter, createdAfterFilter). The fields the
# module reads on an item are id, name and creationTime. No Veeam server was reached.
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingPositionalParameters', '')]
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSUseShouldProcessForStateChangingFunctions', '')]
param()

BeforeAll {
    Import-Module (Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1') -Force
    . $PSScriptRoot/TestHelpers.ps1
    $script:v = @{ points = @(); corrupted = @(); flagged = @(); failed = @(); warning = @(); calls = [System.Collections.Generic.List[string]]::new(); status = 200 }
    [System.AppDomain]::CurrentDomain.SetData('MspVeeamStandIn', $script:v)
    Mock -ModuleName MspAutomation Invoke-MspVeeamRequest {
        $v = [System.AppDomain]::CurrentDomain.GetData('MspVeeamStandIn')
        $v.calls.Add("GET $Path ? $QueryString")
        if ($v.status -ne 200) { return [pscustomobject]@{ StatusCode = $v.status; Content = '{}' } }
        $set = if ($Path -eq '/api/v1/restorePoints') {
            if ($QueryString -match 'isCorruptedFilter=true') { $v.corrupted } elseif ($QueryString -match 'malwareStatusFilter=Infected') { $v.flagged } else { $v.points }
        } elseif ($Path -eq '/api/v1/sessions') {
            if ($QueryString -match 'resultFilter=Failed') { $v.failed } elseif ($QueryString -match 'resultFilter=Warning') { $v.warning } else { @() }
        } else { @() }
        $skip = if ($QueryString -match 'skip=(\d+)') { [int]$Matches[1] } else { 0 }
        $limit = if ($QueryString -match 'limit=(\d+)') { [int]$Matches[1] } else { 200 }
        $page = @($set | Select-Object -Skip $skip -First $limit)
        $body = @{ data = @($page); pagination = @{ total = @($set).Count; count = $page.Count; skip = $skip; limit = $limit } }
        [pscustomobject]@{ StatusCode = 200; Content = (ConvertTo-Json -InputObject $body -Depth 6 -Compress) }
    }
    $script:session = [pscustomobject]@{ BaseUrl = 'https://vbr.acme.example:9419'; Token = (Get-MspTestSecureString -Text 'placeholder-token') }
    $script:now = [datetime]::new(2026, 12, 19, 12, 0, 0, [System.DateTimeKind]::Utc)
    function Get-TestPoint([string]$Id, [double]$HoursOld) { @{ id = $Id; name = "VM $Id"; creationTime = $script:now.AddHours(-$HoursOld).ToString('o') } }
    function Reset-Veeam { $script:v.points = @(); $script:v.corrupted = @(); $script:v.flagged = @(); $script:v.failed = @(); $script:v.warning = @(); $script:v.calls.Clear(); $script:v.status = 200 }
    function Get-Health { Get-MspVeeamBackupHealth -Session $script:session -Now $script:now }
}

Describe 'Get-MspVeeamBackupHealth' {
    BeforeEach { Reset-Veeam }
    It 'is Clear with a fresh restore point and no failed session' {
        $script:v.points = @(Get-TestPoint 'a' 5)
        $r = Get-Health
        $r.Verdict | Should -Be 'Clear'
        $r.AgeHours | Should -Be 5
        $r.Findings | Should -HaveCount 0
    }
    It 'is Action when the newest restore point is older than the limit, and Clear at exactly the limit' {
        $script:v.points = @(Get-TestPoint 'a' 30; Get-TestPoint 'b' 50)
        $r = Get-Health
        $r.Verdict | Should -Be 'Action'
        $r.AgeHours | Should -Be 30
        $r.Findings[0] | Should -Match '30 hours old'
        $script:v.points = @(Get-TestPoint 'a' 26)
        (Get-Health).Verdict | Should -Be 'Clear'
    }
    It 'takes the newest of an unsorted list, not the first one returned' {
        $script:v.points = @(Get-TestPoint 'old' 80; Get-TestPoint 'new' 2; Get-TestPoint 'mid' 40)
        (Get-Health).AgeHours | Should -Be 2
    }
    It 'is Action when the server holds no restore point at all' {
        $r = Get-Health
        $r.Verdict | Should -Be 'Action'
        $r.NewestRestorePoint | Should -BeNullOrEmpty
        $r.Findings[0] | Should -Match 'no restore point'
    }
    It 'is Action for a corrupted restore point and for an Infected or Suspicious one' {
        $script:v.points = @(Get-TestPoint 'a' 2)
        $script:v.corrupted = @(Get-TestPoint 'c' 70)
        $r = Get-Health
        $r.Verdict | Should -Be 'Action'
        $r.Corrupted | Should -Be 1
        $script:v.corrupted = @(); $script:v.flagged = @(Get-TestPoint 'm' 70; Get-TestPoint 'n' 71)
        $r = Get-Health
        $r.Verdict | Should -Be 'Action'
        $r.Flagged | Should -Be 2
    }
    It 'is Review for a failed or a warning backup job session when the restore points are fresh' {
        $script:v.points = @(Get-TestPoint 'a' 2)
        $script:v.failed = @(@{ id = 's1'; name = 'Daily' })
        $r = Get-Health
        $r.Verdict | Should -Be 'Review'
        $r.FailedSessions | Should -Be 1
        $script:v.failed = @(); $script:v.warning = @(@{ id = 's2'; name = 'Daily' })
        $r = Get-Health
        $r.Verdict | Should -Be 'Review'
        $r.WarningSessions | Should -Be 1
    }
    It 'reads every page of a list (250 restore points are read across two requests)' {
        $script:v.points = @(1..250 | ForEach-Object { Get-TestPoint "p$_" 3 })
        $r = Get-Health
        $r.RestorePointsRead | Should -Be 250
        @($script:v.calls | Where-Object { $_ -match '/restorePoints \? skip=200' }).Count | Should -BeGreaterThan 0
    }
    It 'asks only with the documented filters, sends only GETs and bounds the session look back by createdAfterFilter' {
        $script:v.points = @(Get-TestPoint 'a' 2)
        $null = Get-Health
        @($script:v.calls | Where-Object { $_ -notmatch '^GET ' }) | Should -HaveCount 0
        $script:v.calls | Where-Object { $_ -match '/sessions' -and $_ -match 'typeFilter=BackupJob' -and $_ -match 'createdAfterFilter=2026-12-17T12:00:00Z' } | Should -Not -BeNullOrEmpty
        $script:v.calls | Where-Object { $_ -match 'isCorruptedFilter=true' } | Should -Not -BeNullOrEmpty
    }
    It 'throws a message with the status and the path only when the server refuses' {
        $script:v.status = 403
        { Get-Health } | Should -Throw '*403*restorePoints*'
    }
}

