#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# LOCAL ONLY: checks the saved result of the Executor phase (Invoke-MspWindowsAction and the remediation runbook running against the real guest) and re-reads the guest itself.
# The result file is written by ./lab/Invoke-WindowsLab.ps1 -Phase Executor; this file reads the newest one.
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', '')]
param(
    [Parameter(Mandatory)]$Session,
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][securestring]$Password,
    [string]$LogDirectory
)

BeforeAll {
    $file = Get-ChildItem -LiteralPath $LogDirectory -Filter 'executor-*.json' | Sort-Object LastWriteTime | Select-Object -Last 1
    if (-not $file) { throw "No executor-*.json in ${LogDirectory}: run -Phase Executor first." }
    $script:result = Get-Content -LiteralPath $file.FullName -Raw | ConvertFrom-Json
    function Get-ActionRow([string]$Name) { $script:result.Direct.Actions | Where-Object Name -Like $Name | Select-Object -First 1 }
}

Describe 'the module in the guest' {
    It 'ran under PowerShell 7 on Windows Server 2022' {
        $script:result.Direct.IsWindows | Should -BeTrue
        $script:result.Direct.PowerShell | Should -BeLike '7.*'
        $script:result.Direct.OperatingSystem | Should -BeLike '*Windows Server 2022*'
        $script:result.Direct.Computer | Should -Be 'LABDC01'
    }
    It 'is the module from this repository, at the version in its manifest' {
        $manifest = Import-PowerShellDataFile -LiteralPath (Join-Path $PSScriptRoot '../../MspAutomation/MspAutomation.psd1')
        $script:result.Direct.Module | Should -Be $manifest.ModuleVersion
    }
    It 'has PowerShell 7 in the guest right now' {
        $v = Invoke-Command -Session $Session -ScriptBlock { & 'C:\Program Files\PowerShell\7\pwsh.exe' -NoProfile -Command '$PSVersionTable.PSVersion.Major' }
        [int]$v | Should -BeGreaterOrEqual 7
    }
}

Describe 'Invoke-MspWindowsAction, each action run for real with a reading before and after' {
    It 'restart-service restarts a running Spooler: a new process, running again' {
        $a = Get-ActionRow 'restart-service (running service)'
        $a.Verified | Should -BeTrue
        $a.Before.State | Should -Be 'Running'
        $a.After.State | Should -Be 'Running'
        $a.After.ProcessId | Should -Not -Be $a.Before.ProcessId
        $a.Result.Succeeded | Should -BeTrue
        $a.Result.Detail | Should -Be 'service Spooler is Running'
    }
    It 'restart-service brings a stopped Spooler back when the name is given in lower case' {
        $a = Get-ActionRow 'restart-service (stopped service*'
        $a.Verified | Should -BeTrue
        $a.Before.State | Should -Be 'Stopped'
        $a.After.State | Should -Be 'Running'
    }
    It 'restart-service works through Invoke-Command -ComputerName as well' {
        $a = Get-ActionRow 'restart-service (through Invoke-Command*'
        $a.Verified | Should -BeTrue
        $a.After.ProcessId | Should -Not -Be $a.Before.ProcessId
    }
    It 'clear-temp-files removes the 30 old files and keeps the 5 recent ones' {
        $a = Get-ActionRow 'clear-temp-files'
        $a.Verified | Should -BeTrue
        $a.Before.Files | Should -Be 35
        $a.Before.OlderThan7Days | Should -Be 30
        $a.After.Files | Should -Be 5
        $a.After.OlderThan7Days | Should -Be 0
        $a.After.Bytes | Should -Be ($a.Before.Bytes / 35 * 5)
        $a.Result.Detail | Should -BeLike 'freed * bytes'
    }
    It 'reset-dns empties the client cache and registers the machine in DNS again' {
        $a = Get-ActionRow 'reset-dns'
        $a.Verified | Should -BeTrue
        $a.Before.OwnARecordInZone | Should -BeFalse
        $a.Before.Cached | Should -BeTrue
        $a.After.OwnARecordInZone | Should -BeTrue
        $a.After.Cached | Should -BeFalse
    }
    It 'resync-time reports that it did not resync when no time source can be reached, instead of reporting success' {
        $a = Get-ActionRow 'resync-time*'
        $a.Verified | Should -BeTrue
        $a.Result.Succeeded | Should -BeFalse
        $a.Result.Detail | Should -BeLike '*did not resync because no time data was available*'
    }
    It 'verified all of them' { $script:result.Direct.AllVerified | Should -BeTrue }
}

Describe 'Invoke-MspAlertRemediation with the guest as the managed machine' {
    BeforeAll {
        $script:run = $script:result.Runbook | Where-Object Name -EQ 'one run, five alerts'
    }
    It 'remediated the three alerts whose action works here, each checked against the alert list' {
        foreach ($action in 'restart-service', 'clear-temp-files', 'reset-dns') {
            $r = @($script:run.Results | Where-Object { $_.Action -eq $action -and $_.Reason -ne 'service-not-allowlisted' })
            $r | Should -HaveCount 1
            $r[0].Outcome | Should -Be 'Remediated'
            $r[0].Verified | Should -BeTrue
        }
    }
    It 'read the guest after each of the four actions it ran, and found the fault gone for three of them' {
        @($script:run.Readings) | Should -HaveCount 4
        @($script:run.Readings | Where-Object FaultGoneWhenReadBack) | Should -HaveCount 3
    }
    It 'failed for real on the time alert: the real w32tm answer is in the result, the alert stayed and a ticket was opened' {
        $r = @($script:run.Results | Where-Object Action -EQ 'resync-time')
        $r | Should -HaveCount 1
        $r[0].Outcome | Should -Be 'RemediationFailed'
        $r[0].Verified | Should -BeFalse
        $r[0].Detail | Should -BeLike '*did not resync*'
        (@($script:run.Notes) -join ' ') | Should -BeLike '*Automatic action resync-time*still active after 3 check(s)*'
    }
    It 'sent the alert for a service that is not on the allowlist to a person and ran nothing for it' {
        $r = @($script:run.Results | Where-Object Reason -EQ 'service-not-allowlisted')
        $r | Should -HaveCount 1
        $r[0].Outcome | Should -Be 'Ticketed'
        @($script:run.Readings | Where-Object Uid -EQ $r[0].Uid) | Should -HaveCount 0
    }
    It 'opened exactly two tickets, one for each alert a person has to look at' { @($script:run.Tickets) | Should -HaveCount 2 }
}

Describe 'the guest after the run' {
    It 'has Spooler running again' {
        (Invoke-Command -Session $Session -ScriptBlock { (Get-Service Spooler).Status.ToString() }) | Should -Be 'Running'
    }
    It 'has left no test files behind' {
        (Invoke-Command -Session $Session -ScriptBlock { Test-Path 'C:\Windows\Temp\MspLabClearTest' }) | Should -BeFalse
    }
}
