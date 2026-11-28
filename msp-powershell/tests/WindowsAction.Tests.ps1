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
