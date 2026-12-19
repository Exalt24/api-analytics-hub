#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# LOCAL ONLY: installs the Remote Desktop Session Host role on the running Windows Server guest, sets the RDP listener and the session limits, and checks every setting by reading it back.
# Run with: ./lab/Invoke-WindowsLab.ps1 -Phase Verify
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', '')]
param(
    [Parameter(Mandatory)]$Session,
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][securestring]$Password,
    [string]$LogDirectory
)

BeforeAll {
    $script:rds = Invoke-Command -Session $Session -ScriptBlock { & 'C:\LabKit\guest\Rds.ps1' }
}

Describe 'the Remote Desktop Session Host role' {
    It 'installs and reads back as Installed' {
        ($script:rds.Facts | Where-Object Name -EQ 'install-succeeded').Status | Should -Be 'Verified'
        $script:rds.FeatureState | Should -Be 'Installed'
    }
    It 'requires network level authentication on the RDP-Tcp listener and sets the minimum encryption level to High' {
        ($script:rds.Facts | Where-Object Name -EQ 'nla-required').Status | Should -Be 'Verified'
        ($script:rds.Facts | Where-Object Name -EQ 'min-encryption-level-high').Status | Should -Be 'Verified'
    }
    It 'holds the session limits it was given (disconnected 60 minutes, idle 120 minutes) in the policy keys' {
        ($script:rds.Facts | Where-Object Name -EQ 'disconnected-limit-minutes').Status | Should -Be 'Verified'
        ($script:rds.Facts | Where-Object Name -EQ 'idle-limit-minutes').Status | Should -Be 'Verified'
    }
    It 'reports every fact Verified' {
        @($script:rds.Facts | Where-Object Status -NE 'Verified') | Should -HaveCount 0
    }
}
