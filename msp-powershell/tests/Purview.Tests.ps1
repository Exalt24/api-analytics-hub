#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# Purview reads: retention labels and eDiscovery cases. The stand in is an in-memory Graph written from Microsoft's pages for the retentionLabel, ediscoveryCase, legalHold and custodian resources
# (property names, enum values and the @odata.type of the retention duration as the pages print them). No real tenant was reached. Every flagged case has a control beside it that must not be flagged.

[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingPositionalParameters', '')]
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSUseShouldProcessForStateChangingFunctions', '')]
param()

BeforeAll {
    Import-Module (Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1') -Force
    . $PSScriptRoot/TestHelpers.ps1
    $script:g = @{ labels = @(); cases = @(); holds = @{}; custodians = @{}; calls = [System.Collections.Generic.List[string]]::new(); status = 200 }
    [System.AppDomain]::CurrentDomain.SetData('MspPurviewGraph', $script:g)
    Mock -ModuleName MspAutomation Invoke-MspGraphRequest {
        $g = [System.AppDomain]::CurrentDomain.GetData('MspPurviewGraph')
        $reply = { param([int]$Code, $Body) [pscustomobject]@{ StatusCode = $Code; Headers = @{}; Content = ConvertTo-Json -InputObject $Body -Depth 10 -Compress } }
        $g.calls.Add("$Method $Path")
        if ($g.status -ne 200) { return & $reply $g.status @{ error = @{ code = 'Forbidden' } } }
        if ($Method -ne 'GET') { return & $reply 405 @{ error = @{ code = 'methodNotAllowed' } } }
        if ($Path -eq '/security/labels/retentionLabels') { return & $reply 200 @{ value = @($g.labels) } }
        if ($Path -eq '/security/cases/ediscoveryCases') { return & $reply 200 @{ value = @($g.cases) } }
        if ($Path -match '^/security/cases/ediscoveryCases/([^/]+)/legalHolds$') { $k = [uri]::UnescapeDataString($Matches[1]); return & $reply 200 @{ value = @($(if ($g.holds.ContainsKey($k)) { $g.holds[$k] })) } }
        if ($Path -match '^/security/cases/ediscoveryCases/([^/]+)/custodians$') { $k = [uri]::UnescapeDataString($Matches[1]); return & $reply 200 @{ value = @($(if ($g.custodians.ContainsKey($k)) { $g.custodians[$k] })) } }
        return & $reply 404 @{ error = @{ code = 'notFound' } }
    }
    $script:session = [pscustomobject]@{ PSTypeName = 'MspAutomation.GraphSession'; BaseUrl = 'https://graph.microsoft.com'; Token = (Get-MspTestSecureString -Text 'placeholder-token') }
    function New-Label([string]$Id, [string]$Name, [string]$Behavior, [string]$Action, $Days, [bool]$InUse = $true, [switch]$Forever) {
        $duration = if ($Forever) { @{ '@odata.type' = '#microsoft.graph.security.retentionDurationForever' } } else { @{ '@odata.type' = '#microsoft.graph.security.retentionDurationInDays'; days = $Days } }
        @{ id = $Id; displayName = $Name; behaviorDuringRetentionPeriod = $Behavior; actionAfterRetentionPeriod = $Action; retentionTrigger = 'dateLabeled'; retentionDuration = $duration; isInUse = $InUse }
    }
    function Reset-Graph { $script:g.labels = @(); $script:g.cases = @(); $script:g.holds.Clear(); $script:g.custodians.Clear(); $script:g.calls.Clear(); $script:g.status = 200 }
}

Describe 'Get-MspRetentionLabel' {
    BeforeEach { Reset-Graph }
    It 'flags a label that deletes after a retention period under a year, with the days named' {
        $script:g.labels = @(New-Label 'L1' 'Short delete' 'retain' 'delete' 90)
        $r = Get-MspRetentionLabel -Session $script:session
        $r.Verdict | Should -Be 'Review'
        $r.Labels[0].Risk | Should -Be 'Review'
        $r.Labels[0].Days | Should -Be 90
        $r.Labels[0].Findings -join ' ' | Should -Match '90 days'
    }
    It 'does not flag the same delete action at exactly a year or longer' {
        $script:g.labels = @(New-Label 'L1' 'Year' 'retain' 'delete' 365; New-Label 'L2' 'Seven years' 'retainAsRecord' 'delete' 2555)
        $r = Get-MspRetentionLabel -Session $script:session
        $r.Verdict | Should -Be 'Clear'
        @($r.Labels.Risk | Select-Object -Unique) | Should -Be @('None')
    }
    It 'flags a delete with no retention period and a forever hold that also deletes' {
        $script:g.labels = @(New-Label 'L1' 'Delete now' 'doNotRetain' 'delete' 0; New-Label 'L2' 'Forever then delete' 'retain' 'delete' $null -Forever)
        $r = Get-MspRetentionLabel -Session $script:session
        $r.Review | Should -HaveCount 2
        $r.Labels[1].Forever | Should -BeTrue
    }
    It 'does not flag a forever hold with no action afterwards' {
        $script:g.labels = @(New-Label 'L1' 'Keep forever' 'retain' 'none' $null -Forever)
        (Get-MspRetentionLabel -Session $script:session).Verdict | Should -Be 'Clear'
    }
    It 'reports a regulatory record and an unused label as information without a Review' {
        $script:g.labels = @(New-Label 'L1' 'Regulatory' 'retainAsRegulatoryRecord' 'none' 3650; New-Label 'L2' 'Unused' 'retain' 'none' 365 $false)
        $r = Get-MspRetentionLabel -Session $script:session
        $r.Verdict | Should -Be 'Clear'
        $r.Labels[0].Findings -join ' ' | Should -Match 'cannot be edited'
        $r.Labels[1].Findings -join ' ' | Should -Match 'not used'
        $r.Labels[1].InUse | Should -BeFalse
    }
    It 'reads an empty tenant as Clear with nothing read, and reads only (no write call is ever sent)' {
        $r = Get-MspRetentionLabel -Session $script:session
        $r.LabelsRead | Should -Be 0
        $r.Verdict | Should -Be 'Clear'
        @($script:g.calls | Where-Object { $_ -notmatch '^GET ' }) | Should -HaveCount 0
    }
    It 'throws a message with the status and the path only when Graph refuses' {
        $script:g.status = 403
        { Get-MspRetentionLabel -Session $script:session } | Should -Throw '*403*retentionLabels*'
    }
}

Describe 'Get-MspEDiscoveryCase' {
    BeforeEach { Reset-Graph }
    BeforeAll {
        function Add-Case([string]$Id, [string]$Status, $Holds = @(), $Custodians = @()) {
            $script:g.cases = @($script:g.cases) + @(@{ id = $Id; displayName = "Case $Id"; status = $Status })
            $script:g.holds[$Id] = $Holds
            $script:g.custodians[$Id] = $Custodians
        }
    }
    It 'flags an active case with no legal hold' {
        Add-Case 'C1' 'active'
        $r = Get-MspEDiscoveryCase -Session $script:session
        $r.Verdict | Should -Be 'Review'
        $r.Cases[0].Findings -join ' ' | Should -Match 'no legal hold'
    }
    It 'does not flag an active case with an enabled hold and a custodian' {
        Add-Case 'C1' 'active' @(@{ id = 'H1'; displayName = 'Hold'; isEnabled = $true; status = 'success' }) @(@{ id = 'U1'; email = 'ada@acme.example'; status = 'active' })
        $r = Get-MspEDiscoveryCase -Session $script:session
        $r.Verdict | Should -Be 'Clear'
        $r.Cases[0].EnabledHolds | Should -Be 1
        $r.Cases[0].Custodians | Should -Be 1
    }
    It 'flags an active case whose holds are all switched off' {
        Add-Case 'C1' 'active' @(@{ id = 'H1'; isEnabled = $false; status = 'success' })
        (Get-MspEDiscoveryCase -Session $script:session).Cases[0].Findings -join ' ' | Should -Match 'switched off'
    }
    It 'rates a hold in error High and the verdict Action' {
        Add-Case 'C1' 'active' @(@{ id = 'H1'; isEnabled = $true; status = 'error' })
        $r = Get-MspEDiscoveryCase -Session $script:session
        $r.Verdict | Should -Be 'Action'
        $r.Cases[0].Risk | Should -Be 'High'
        $r.Flagged | Should -HaveCount 1
    }
    It 'flags a closed case that still has an enabled hold, and not a closed case with none' {
        Add-Case 'C1' 'closed' @(@{ id = 'H1'; isEnabled = $true; status = 'success' })
        Add-Case 'C2' 'closed'
        $r = Get-MspEDiscoveryCase -Session $script:session
        $r.Cases[0].Risk | Should -Be 'Review'
        $r.Cases[1].Risk | Should -Be 'None'
    }
    It 'reads a pending delete case without a finding' {
        Add-Case 'C1' 'pendingDelete'
        (Get-MspEDiscoveryCase -Session $script:session).Verdict | Should -Be 'Clear'
    }
    It 'asks for each case its own holds and custodians, escapes the case id and sends only GETs' {
        Add-Case 'C 1' 'active' @(@{ id = 'H1'; isEnabled = $true; status = 'success' })
        $null = Get-MspEDiscoveryCase -Session $script:session
        $script:g.calls | Should -Contain 'GET /security/cases/ediscoveryCases/C%201/legalHolds'
        $script:g.calls | Should -Contain 'GET /security/cases/ediscoveryCases/C%201/custodians'
        @($script:g.calls | Where-Object { $_ -notmatch '^GET ' }) | Should -HaveCount 0
    }
    It 'throws a message with the status and the path only when Graph refuses' {
        $script:g.status = 403
        { Get-MspEDiscoveryCase -Session $script:session } | Should -Throw '*403*ediscoveryCases*'
    }
}
