#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# The module's shape: a valid manifest, comment based help on every exported function, -WhatIf and -Confirm on every function that changes something (and on none that only reads),
# typed parameters, and strict mode.

BeforeDiscovery {
    $script:manifestPath = Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1'
    $script:exported = (Import-PowerShellDataFile $script:manifestPath).FunctionsToExport
}

BeforeAll {
    $script:manifestPath = Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1'
    $script:exported = (Import-PowerShellDataFile $script:manifestPath).FunctionsToExport
    Import-Module $script:manifestPath -Force
}

Describe 'MspAutomation module' {
    It 'has a manifest that passes Test-ModuleManifest and asks for PowerShell 7' {
        $m = Test-ModuleManifest -Path $script:manifestPath
        $m.PowerShellVersion | Should -Be '7.0'
        $m.Version.ToString() | Should -Be '0.2.0'
    }
    It 'exports exactly the functions the manifest lists, and no private helper' {
        $actual = @((Get-Module MspAutomation).ExportedFunctions.Keys | Sort-Object)
        $actual | Should -Be @($script:exported | Sort-Object)
        $actual | Should -Not -Contain 'Invoke-MspHttp'
        $actual | Should -Not -Contain 'Get-MspRuleSet'
    }
    It 'runs in strict mode: reading a variable that was never set is an error, not $null' {
        (Get-Content -LiteralPath (Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psm1') -Raw) | Should -Match 'Set-StrictMode -Version Latest'
        InModuleScope MspAutomation {
            { $null = $thisVariableWasNeverSet } | Should -Throw
        }
    }
}

Describe 'Exported function <_>' -ForEach $script:exported {
    BeforeAll {
        $script:help = Get-Help $_ -Full
        $script:cmd = Get-Command $_
    }
    It 'has a synopsis, a description and an example' {
        $script:help.Synopsis | Should -Not -BeNullOrEmpty
        $script:help.Synopsis | Should -Not -Match '^\s*\S+\s*(\[|-)'   # not the auto generated syntax line
        $script:help.description | Should -Not -BeNullOrEmpty
        @($script:help.examples.example).Count | Should -BeGreaterThan 0
    }
    It 'describes every parameter it declares' {
        $own = $script:cmd.Parameters.Keys | Where-Object { $_ -notin [System.Management.Automation.PSCmdlet]::CommonParameters -and $_ -notin [System.Management.Automation.PSCmdlet]::OptionalCommonParameters }
        foreach ($name in $own) {
            $p = @($script:help.parameters.parameter) | Where-Object name -EQ $name
            ($p.description | Out-String).Trim() | Should -Not -BeNullOrEmpty -Because "parameter -$name has no help text"
        }
    }
    It 'declares an output type and uses CmdletBinding' {
        $script:cmd.OutputType | Should -Not -BeNullOrEmpty
        $script:cmd.CmdletBinding | Should -BeTrue
    }
    It 'gives every parameter a type (no untyped parameter)' {
        foreach ($p in $script:cmd.Parameters.Values | Where-Object { $_.Name -notin [System.Management.Automation.PSCmdlet]::CommonParameters -and $_.Name -notin [System.Management.Automation.PSCmdlet]::OptionalCommonParameters }) {
            $p.ParameterType | Should -Not -Be ([object]) -Because "parameter -$($p.Name) is declared as object"
        }
    }
}

Describe 'WhatIf and Confirm' {
    It '<name> supports -WhatIf and -Confirm' -ForEach @(
        @{ name = 'New-ConnectWiseTicket' }, @{ name = 'Update-ConnectWiseTicket' }, @{ name = 'Add-ConnectWiseTicketNote' }
        @{ name = 'Invoke-MspAlertRemediation' }, @{ name = 'Invoke-MspWindowsAction' }, @{ name = 'Invoke-MspTicketTriage' }
        @{ name = 'Invoke-MspUserOnboarding' }, @{ name = 'Invoke-MspUserOffboarding' }, @{ name = 'Undo-MspUserOnboarding' }, @{ name = 'Undo-MspUserOffboarding' }
        @{ name = 'Invoke-MspPatchOrchestration' }, @{ name = 'Undo-MspPatchMaintenance' }, @{ name = 'Set-NinjaDeviceMaintenance' }, @{ name = 'Clear-NinjaDeviceMaintenance' }
        @{ name = 'New-ConnectWiseConfiguration' }, @{ name = 'Update-ConnectWiseConfiguration' }, @{ name = 'Compare-MspInventory' }, @{ name = 'Undo-MspInventoryFix' }
    ) {
        (Get-Command $name).Parameters.Keys | Should -Contain 'WhatIf'
        (Get-Command $name).Parameters.Keys | Should -Contain 'Confirm'
    }
    It '<name> only reads, so it has neither (positive control for the check above)' -ForEach @(
        @{ name = 'Get-NinjaAlert' }, @{ name = 'Get-ConnectWiseTicket' }, @{ name = 'Resolve-MspRemediationAction' }, @{ name = 'Connect-NinjaOne' }
        @{ name = 'Connect-MspGraph' }, @{ name = 'Get-MspGraphUser' }, @{ name = 'Get-NinjaDevice' }, @{ name = 'Get-NinjaDevicePatch' }, @{ name = 'Test-MspMaintenanceWindow' }
        @{ name = 'Resolve-MspPatchDecision' }, @{ name = 'Get-ConnectWiseConfiguration' }, @{ name = 'Get-MspAutomationReport' }
    ) {
        (Get-Command $name).Parameters.Keys | Should -Not -Contain 'WhatIf'
    }
}
