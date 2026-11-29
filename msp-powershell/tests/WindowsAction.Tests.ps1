#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# Invoke-MspWindowsAction, the real executor. What runs here is only what needs no Windows: the refusals that come BEFORE the platform check. The work itself (deleting temp files,
# restarting a service, resetting DNS, resyncing time) is written and documented and has never run in this repository's tests, whose CI runner is Linux.

BeforeAll {
    Import-Module (Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1') -Force
    # The message a call fails with, or 'returned' when it did not fail.
    function Get-Outcome([scriptblock]$Block) {
        try { $null = & $Block; 'returned' } catch { $_.Exception.Message }
    }
}

Describe 'Invoke-MspWindowsAction refusals that need no Windows' {
    It 'refuses an action that is not one of the four' {
        { Invoke-MspWindowsAction -Action 'reboot' } | Should -Throw
        { Invoke-MspWindowsAction -Action 'format-disk' } | Should -Throw
    }
    It 'refuses a service that is not on the allowlist, and an allowlisted one gets past that check' {
        Get-Outcome { Invoke-MspWindowsAction -Action restart-service -Service 'Dhcp' -WhatIf } | Should -BeLike '*not on the allowlist*'
        Get-Outcome { Invoke-MspWindowsAction -Action restart-service -Service 'Spooler' -WhatIf } | Should -Not -BeLike '*allowlist*'
    }
    It 'refuses restart-service with no service, and a service on an action that takes none' {
        Get-Outcome { Invoke-MspWindowsAction -Action restart-service } | Should -BeLike '*not on the allowlist*'
        Get-Outcome { Invoke-MspWindowsAction -Action reset-dns -Service 'Spooler' } | Should -BeLike '*takes no service*'
        Get-Outcome { Invoke-MspWindowsAction -Action reset-dns -WhatIf } | Should -Not -BeLike '*takes no service*'
    }
    It 'matches the allowlist ignoring case and honours a list the caller passes' {
        Get-Outcome { Invoke-MspWindowsAction -Action restart-service -Service 'spooler' -ServiceAllowlist @('Spooler') -WhatIf } | Should -Not -BeLike '*allowlist*'
        Get-Outcome { Invoke-MspWindowsAction -Action restart-service -Service 'Spooler' -ServiceAllowlist @('BITS') -WhatIf } | Should -BeLike '*not on the allowlist*'
    }
    It 'refuses to run on a system that is not Windows' -Skip:$IsWindows {
        Get-Outcome { Invoke-MspWindowsAction -Action reset-dns -WhatIf } | Should -BeLike '*Windows only*'
        Get-Outcome { Invoke-MspWindowsAction -Action restart-service -Service 'Spooler' -WhatIf } | Should -BeLike '*Windows only*'
    }
    It 'under -WhatIf on Windows reports that nothing was run' -Skip:(-not $IsWindows) {
        $r = Invoke-MspWindowsAction -Action reset-dns -WhatIf
        $r.Succeeded | Should -BeFalse
        $r.Detail | Should -BeLike 'WhatIf*'
    }
}

Describe 'the arguments of one Windows action' {
    # Found by the first real run on a Windows Server (docs/windows-lab.md): the arguments were built with an if expression that unrolled the one element array to the string 'Spooler',
    # and splatting a string splats its characters, so the call asked for a service named 'S'. This part needs no Windows.
    It 'is an array holding the service name for restart-service, and splatting it passes the whole name' {
        InModuleScope MspAutomation {
            $a = Get-MspWindowsActionArgument -Action restart-service -Service 'Spooler'
            , $a | Should -BeOfType [string[]]
            $a.Count | Should -Be 1
            $a[0] | Should -Be 'Spooler'
            $probe = { param($Name) $Name }
            (& $probe @a) | Should -Be 'Spooler'
        }
    }
    It 'is an empty array for <action>, which takes no argument' -ForEach @(@{ action = 'clear-temp-files' }, @{ action = 'reset-dns' }, @{ action = 'resync-time' }) {
        InModuleScope MspAutomation -Parameters @{ Action = $action } {
            $a = Get-MspWindowsActionArgument -Action $Action -Service ''
            , $a | Should -BeOfType [string[]]
            $a.Count | Should -Be 0
        }
    }
}
