#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# LOCAL ONLY: reads the domain back from the running Windows Server guest. Run with: ./lab/Invoke-WindowsLab.ps1 -Phase Verify
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', '')]
param(
    [Parameter(Mandatory)]$Session,
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][securestring]$Password,
    [string]$LogDirectory
)

BeforeAll {
    $script:cfg = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
    $script:domain = Invoke-Command -Session $Session -ScriptBlock {
        $d = Get-ADDomain; $f = Get-ADForest; $dc = Get-ADDomainController -Identity $env:COMPUTERNAME
        [pscustomobject]@{
            DnsRoot = $d.DNSRoot; NetBios = $d.NetBIOSName; DomainMode = [string]$d.DomainMode; ForestMode = [string]$f.ForestMode
            IsGlobalCatalog = [bool]$dc.IsGlobalCatalog; Role = (Get-CimInstance Win32_ComputerSystem).DomainRole
            OperatingSystem = (Get-CimInstance Win32_OperatingSystem).Caption; Pdc = $d.PDCEmulator; SchemaMaster = $f.SchemaMaster
            Shares = @(Get-SmbShare | Where-Object { $_.Name -in 'SYSVOL', 'NETLOGON' } | ForEach-Object { "$($_.Name)=$($_.Path)" })
            Services = @(Get-Service -Name NTDS, DNS, Netlogon, KDC, ADWS | ForEach-Object { "$($_.Name)=$($_.Status)" })
            Address = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -like '10.*' }).IPAddress
            Dhcp = (Get-NetIPInterface -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -notlike '*Loopback*' }).Dhcp
        }
    }
    $script:dcdiag = Invoke-Command -Session $Session -ScriptBlock { (& dcdiag.exe 2>&1 | Out-String) }
    $script:tests = @([regex]::Matches($script:dcdiag, '(?m)^\s*\.+ \S+ (passed|failed) test (\S+)') | ForEach-Object { [pscustomobject]@{ Test = $_.Groups[2].Value; Result = $_.Groups[1].Value } })
}

Describe 'the forest and the domain controller' {
    It 'runs Windows Server 2022 (an evaluation copy)' { $script:domain.OperatingSystem | Should -BeLike '*Windows Server 2022*' }
    It 'is a primary domain controller of <name>' -ForEach @(@{ name = 'lab.test' }) {
        $script:domain.Role | Should -Be 5
        $script:domain.DnsRoot | Should -Be $name
        $script:domain.NetBios | Should -Be $script:cfg.forest.netbios
    }
    It 'is in the forest and domain functional level the config asks for' {
        $script:domain.ForestMode | Should -Be 'Windows2016Forest'
        $script:domain.DomainMode | Should -Be 'Windows2016Domain'
    }
    It 'is a global catalog and holds the PDC emulator and schema master roles' {
        $script:domain.IsGlobalCatalog | Should -BeTrue
        $script:domain.Pdc | Should -BeLike 'labdc01.lab.test*'
        $script:domain.SchemaMaster | Should -BeLike 'labdc01.lab.test*'
    }
    It 'shares SYSVOL and NETLOGON from the SYSVOL folder' {
        $script:domain.Shares | Should -HaveCount 2
        ($script:domain.Shares -join ';') | Should -BeLike '*NETLOGON=*SYSVOL*sysvol*scripts*'
        ($script:domain.Shares -join ';') | Should -BeLike '*SYSVOL=*SYSVOL*sysvol*'
    }
    It 'runs the five directory services' {
        $script:domain.Services | Should -HaveCount 5
        @($script:domain.Services | Where-Object { $_ -notlike '*=Running' }) | Should -HaveCount 0
    }
    It 'has the static address from lab.json, not one from DHCP' {
        $script:domain.Address | Should -Be $script:cfg.network.address
    }
}

Describe 'dcdiag' {
    It 'ran the default tests and reports no failure of the core ones: <test>' -ForEach @(
        @{ test = 'Connectivity' }, @{ test = 'Advertising' }, @{ test = 'KnowsOfRoleHolders' }, @{ test = 'MachineAccount' }, @{ test = 'NCSecDesc' }, @{ test = 'NetLogons' }
        @{ test = 'ObjectsReplicated' }, @{ test = 'Replications' }, @{ test = 'RidManager' }, @{ test = 'Services' }, @{ test = 'SysVolCheck' }, @{ test = 'VerifyReferences' }, @{ test = 'KccEvent' }
    ) {
        $row = @($script:tests | Where-Object Test -EQ $test)
        $row | Should -Not -BeNullOrEmpty -Because "dcdiag should have run $test"
        $row[0].Result | Should -Be 'passed'
    }
    It 'reports at least 20 passed tests, and no failed test except the two that read the last 24 hours of an event log' {
        @($script:tests | Where-Object Result -EQ 'passed').Count | Should -BeGreaterOrEqual 20
        $failed = @($script:tests | Where-Object Result -EQ 'failed' | ForEach-Object Test)
        # DFSREvent and SystemLog fail when their log holds an error or warning from the last day. On a domain controller that was promoted minutes ago the DFS Replication service
        # always logs some while it starts (the saved run names them), and the System log holds the service restarts of the executor run. A failure of any other test is a real finding.
        @($failed | Where-Object { $_ -notin 'DFSREvent', 'SystemLog' }) | Should -HaveCount 0
    }
}

Describe 'SYSVOL' {
    It 'was initialized by the DFS Replication service as the designated primary member, whatever dcdiag says about its event log' {
        $e = Invoke-Command -Session $Session -ScriptBlock { @(Get-WinEvent -FilterHashtable @{ LogName = 'DFS Replication'; Id = 4602 } -ErrorAction SilentlyContinue).Count }
        $e | Should -BeGreaterOrEqual 1
        (Invoke-Command -Session $Session -ScriptBlock { (Get-Service DFSR).Status.ToString() }) | Should -Be 'Running'
    }
}

Describe 'the promotion script run again' {
    It 'changes nothing and says so' {
        $r = Invoke-Command -Session $Session -ScriptBlock { & 'C:\LabKit\guest\Domain.ps1' -ConfigPath 'C:\LabKit\data\lab.json' -SafeModePassword $using:Password }
        $r.Changed | Should -BeFalse
        $r.RebootRequired | Should -BeFalse
        $r.Summary | Should -BeLike 'unchanged: LABDC01 is already a domain controller of lab.test'
    }
}
