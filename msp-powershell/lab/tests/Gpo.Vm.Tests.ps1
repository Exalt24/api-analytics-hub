#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# LOCAL ONLY: reads the OU tree, the password policy and the GPOs back from the running Windows Server guest. Run with: ./lab/Invoke-WindowsLab.ps1 -Phase Verify
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', '')]
param(
    [Parameter(Mandatory)]$Session,
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][securestring]$Password,
    [string]$LogDirectory
)

BeforeAll {
    $script:cfg = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
    $script:state = Invoke-Command -Session $Session -ScriptBlock {
        $dn = (Get-ADDomain).DistinguishedName
        $policy = Get-ADDefaultDomainPasswordPolicy
        $gpos = @{}
        foreach ($n in 'LAB-Logon-Banner', 'LAB-DC-Hardening', 'LAB-Workstation-Lockscreen', 'LAB-Server-Firewall') {
            $g = Get-GPO -Name $n -ErrorAction SilentlyContinue
            $gpos[$n] = if ($g) { [pscustomobject]@{ Exists = $true; Status = [string]$g.GpoStatus; Comment = $g.Description } } else { [pscustomobject]@{ Exists = $false } }
        }
        [pscustomobject]@{
            DomainDn = $dn
            Ous = @(Get-ADOrganizationalUnit -Filter * | Where-Object { $_.DistinguishedName -like '*OU=LabCorp,*' -or $_.Name -eq 'LabCorp' } | ForEach-Object { $_.DistinguishedName } | Sort-Object)
            Protected = @(Get-ADOrganizationalUnit -Filter * -Properties ProtectedFromAccidentalDeletion | Where-Object { $_.Name -in 'LabCorp', 'Servers', 'Workstations', 'Users', 'Disabled' } | ForEach-Object { [bool]$_.ProtectedFromAccidentalDeletion })
            Policy = [pscustomobject]@{ MinLen = $policy.MinPasswordLength; Complex = $policy.ComplexityEnabled; History = $policy.PasswordHistoryCount; MaxAge = $policy.MaxPasswordAge.TotalDays; MinAge = $policy.MinPasswordAge.TotalDays
                Threshold = $policy.LockoutThreshold; Duration = $policy.LockoutDuration.TotalMinutes; Window = $policy.LockoutObservationWindow.TotalMinutes }
            Gpos = $gpos
        }
    }
    function Get-GpoValue([string]$Gpo, [string]$Key, [string]$Name) {
        Invoke-Command -Session $Session -ScriptBlock { $v = Get-GPRegistryValue -Name $using:Gpo -Key $using:Key -ValueName $using:Name -ErrorAction SilentlyContinue; if ($v) { [string]$v.Value } }
    }
    function Get-LinkRow([string]$Target) {
        Invoke-Command -Session $Session -ScriptBlock { @((Get-GPInheritance -Target $using:Target).GpoLinks | ForEach-Object { "$($_.DisplayName)|$($_.Enabled)|$($_.Enforced)" }) }
    }
}

Describe 'the OU tree' {
    It 'has LabCorp with Servers, Workstations, Users and Disabled under it' {
        $script:state.Ous | Should -Be @(
            'OU=Disabled,OU=LabCorp,DC=lab,DC=test', 'OU=LabCorp,DC=lab,DC=test', 'OU=Servers,OU=LabCorp,DC=lab,DC=test', 'OU=Users,OU=LabCorp,DC=lab,DC=test', 'OU=Workstations,OU=LabCorp,DC=lab,DC=test')
    }
    It 'protects every OU from accidental deletion' { @($script:state.Protected | Where-Object { -not $_ }) | Should -HaveCount 0 }
}

Describe 'the domain password and lockout policy, read back from Active Directory' {
    It 'asks for 12 characters, complexity and 24 remembered passwords' {
        $script:state.Policy.MinLen | Should -Be 12
        $script:state.Policy.Complex | Should -BeTrue
        $script:state.Policy.History | Should -Be 24
    }
    It 'expires a password after 90 days and not before 1 day' {
        $script:state.Policy.MaxAge | Should -Be 90
        $script:state.Policy.MinAge | Should -Be 1
    }
    It 'locks an account for 30 minutes after 5 bad passwords counted over 30 minutes' {
        $script:state.Policy.Threshold | Should -Be 5
        $script:state.Policy.Duration | Should -Be 30
        $script:state.Policy.Window | Should -Be 30
    }
}

Describe 'the GPOs' {
    It 'exist: <name>' -ForEach @(@{ name = 'LAB-Logon-Banner' }, @{ name = 'LAB-DC-Hardening' }, @{ name = 'LAB-Workstation-Lockscreen' }, @{ name = 'LAB-Server-Firewall' }) {
        $script:state.Gpos[$name].Exists | Should -BeTrue
        $script:state.Gpos[$name].Status | Should -Be 'AllSettingsEnabled'
    }
    It 'store <name> as <data> in <gpo>' -ForEach @(
        @{ gpo = 'LAB-Logon-Banner'; key = 'HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'; name = 'legalnoticecaption'; data = 'Authorised use only' }
        @{ gpo = 'LAB-DC-Hardening'; key = 'HKLM\SYSTEM\CurrentControlSet\Services\LanmanServer\Parameters'; name = 'SMB1'; data = '0' }
        @{ gpo = 'LAB-DC-Hardening'; key = 'HKLM\SYSTEM\CurrentControlSet\Control\Lsa'; name = 'LmCompatibilityLevel'; data = '5' }
        @{ gpo = 'LAB-Workstation-Lockscreen'; key = 'HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'; name = 'InactivityTimeoutSecs'; data = '900' }
        @{ gpo = 'LAB-Workstation-Lockscreen'; key = 'HKCU\Software\Policies\Microsoft\Windows\Control Panel\Desktop'; name = 'ScreenSaverIsSecure'; data = '1' }
        @{ gpo = 'LAB-Server-Firewall'; key = 'HKLM\SOFTWARE\Policies\Microsoft\WindowsFirewall\DomainProfile'; name = 'DefaultInboundAction'; data = '1' }
    ) {
        Get-GpoValue -Gpo $gpo -Key $key -Name $name | Should -Be $data
    }
    It 'keeps the RDP firewall rule string of LAB-Server-Firewall intact' {
        Get-GpoValue -Gpo 'LAB-Server-Firewall' -Key 'HKLM\SOFTWARE\Policies\Microsoft\WindowsFirewall\FirewallRules' -Name 'LabRdpIn' | Should -BeLike 'v2.31|Action=Allow|Active=TRUE|Dir=In|Protocol=6|LPort=3389|RA4=10.0.0.0/8|*'
    }
}

Describe 'the links, read back with Get-GPInheritance' {
    It 'links the banner to the domain, enabled and not enforced' { Get-LinkRow 'DC=lab,DC=test' | Should -Contain 'LAB-Logon-Banner|True|False' }
    It 'links the hardening policy to Domain Controllers' { Get-LinkRow 'OU=Domain Controllers,DC=lab,DC=test' | Should -Contain 'LAB-DC-Hardening|True|False' }
    It 'links the lock screen policy to Workstations only' {
        Get-LinkRow 'OU=Workstations,OU=LabCorp,DC=lab,DC=test' | Should -Contain 'LAB-Workstation-Lockscreen|True|False'
        Get-LinkRow 'OU=Servers,OU=LabCorp,DC=lab,DC=test' | Should -Not -Contain 'LAB-Workstation-Lockscreen|True|False'
    }
    It 'links the firewall policy to Servers' { Get-LinkRow 'OU=Servers,OU=LabCorp,DC=lab,DC=test' | Should -Contain 'LAB-Server-Firewall|True|False' }
    It 'lets Servers inherit the banner from the domain' {
        $inherited = Invoke-Command -Session $Session -ScriptBlock { @((Get-GPInheritance -Target 'OU=Servers,OU=LabCorp,DC=lab,DC=test').InheritedGpoLinks | ForEach-Object { $_.DisplayName }) }
        $inherited | Should -Contain 'LAB-Logon-Banner'
    }
}

Describe 'the effect on the domain controller after gpupdate /force' {
    It 'shows the banner caption in the registry the policy writes to' {
        Invoke-Command -Session $Session -ScriptBlock { & gpupdate.exe /force /target:computer | Out-Null }
        $v = Invoke-Command -Session $Session -ScriptBlock { (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System' -Name legalnoticecaption -ErrorAction SilentlyContinue).legalnoticecaption }
        $v | Should -Be 'Authorised use only'
    }
    It 'shows SMB1 off and NTLMv2-only in the registry' {
        $v = Invoke-Command -Session $Session -ScriptBlock { "$((Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\LanmanServer\Parameters' -Name SMB1).SMB1)|$((Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Lsa' -Name LmCompatibilityLevel).LmCompatibilityLevel)" }
        $v | Should -Be '0|5'
    }
    It 'lists both policies as applied in gpresult' {
        $text = Invoke-Command -Session $Session -ScriptBlock { & gpresult.exe /scope computer /r 2>&1 | Out-String }
        $text | Should -Match 'LAB-Logon-Banner'
        $text | Should -Match 'LAB-DC-Hardening'
    }
    It 'does not apply the workstation policy to the domain controller' {
        $text = Invoke-Command -Session $Session -ScriptBlock { & gpresult.exe /scope computer /r 2>&1 | Out-String }
        $text | Should -Not -Match 'LAB-Workstation-Lockscreen'
    }
}

Describe 'the GPO report' {
    It 'is an HTML report that lists the setting the policy makes' {
        $html = Invoke-Command -Session $Session -ScriptBlock { Get-GPOReport -Name 'LAB-DC-Hardening' -ReportType Html }
        $html | Should -BeLike '*LAB-DC-Hardening*'
        $html | Should -BeLike '*LmCompatibilityLevel*'
    }
}

Describe 'the GPO script run again' {
    It 'changes nothing and says so' {
        $r = Invoke-Command -Session $Session -ScriptBlock { & 'C:\LabKit\guest\Gpo.ps1' -ConfigPath 'C:\LabKit\data\lab.json' }
        $r.Changed | Should -BeFalse
        $r.Summary | Should -BeLike 'unchanged; 4 GPOs*'
    }
    It 'puts back a value that was changed in the GPO' {
        Invoke-Command -Session $Session -ScriptBlock { $null = Set-GPRegistryValue -Name 'LAB-DC-Hardening' -Key 'HKLM\SYSTEM\CurrentControlSet\Control\Lsa' -ValueName LmCompatibilityLevel -Type DWord -Value 3 }
        Get-GpoValue -Gpo 'LAB-DC-Hardening' -Key 'HKLM\SYSTEM\CurrentControlSet\Control\Lsa' -Name 'LmCompatibilityLevel' | Should -Be '3'
        $r = Invoke-Command -Session $Session -ScriptBlock { & 'C:\LabKit\guest\Gpo.ps1' -ConfigPath 'C:\LabKit\data\lab.json' }
        $r.Changed | Should -BeTrue
        Get-GpoValue -Gpo 'LAB-DC-Hardening' -Key 'HKLM\SYSTEM\CurrentControlSet\Control\Lsa' -Name 'LmCompatibilityLevel' | Should -Be '5'
    }
}
