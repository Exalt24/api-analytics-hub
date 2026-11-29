#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# LOCAL ONLY: reads the DNS zones back from the running Windows Server guest. Run with: ./lab/Invoke-WindowsLab.ps1 -Phase Verify
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', '')]
param(
    [Parameter(Mandatory)]$Session,
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][securestring]$Password,
    [string]$LogDirectory
)

BeforeAll {
    $script:cfg = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
    function Get-Answer([string]$Name, [string]$Type) {
        Invoke-Command -Session $Session -ScriptBlock {
            $recordName = $using:Name
            $recordType = $using:Type
            @(Resolve-DnsName -Name $recordName -Type $recordType -Server 127.0.0.1 -DnsOnly -ErrorAction SilentlyContinue | Where-Object { $_.Type -eq $recordType } | ForEach-Object { if ($recordType -eq 'A') { $_.IPAddress } else { $_.NameHost.TrimEnd('.') } })
        }
    }
}

Describe 'forward records, read back with Resolve-DnsName against the guest' {
    It 'resolves the A record <name> to <address>' -ForEach @(
        @{ name = 'app01'; address = '10.0.2.50' }, @{ name = 'files01'; address = '10.0.2.51' }, @{ name = 'print01'; address = '10.0.2.52' }
    ) {
        @(Get-Answer "$name.lab.test" 'A') | Should -Be @($address)
    }
    It 'resolves the CNAME <name> to <target>' -ForEach @(
        @{ name = 'files'; target = 'files01.lab.test' }, @{ name = 'intranet'; target = 'app01.lab.test' }
    ) {
        @(Get-Answer "$name.lab.test" 'CNAME') | Should -Be @($target)
    }
    It 'follows a CNAME to the address of the host it names' {
        $r = Invoke-Command -Session $Session -ScriptBlock { @(Resolve-DnsName -Name 'intranet.lab.test' -Server 127.0.0.1 -DnsOnly | Where-Object { $_.Type -eq 'A' } | ForEach-Object IPAddress) }
        $r | Should -Be @('10.0.2.50')
    }
    It 'knows the domain controller itself, registered by the promotion' {
        @(Get-Answer 'labdc01.lab.test' 'A') | Should -Be @('10.0.2.15')
    }
    It 'answers NXDOMAIN for a name nobody created' {
        $r = Invoke-Command -Session $Session -ScriptBlock { @(Resolve-DnsName -Name 'nothing-here.lab.test' -Type A -Server 127.0.0.1 -DnsOnly -ErrorAction SilentlyContinue).Count }
        $r | Should -Be 0
    }
}

Describe 'the reverse lookup zone' {
    It 'exists as an Active Directory integrated primary zone named 2.0.10.in-addr.arpa' {
        $z = Invoke-Command -Session $Session -ScriptBlock { Get-DnsServerZone -Name '2.0.10.in-addr.arpa' | Select-Object ZoneName, ZoneType, IsDsIntegrated, IsReverseLookupZone, DynamicUpdate | ForEach-Object { "$($_.ZoneType)|$($_.IsDsIntegrated)|$($_.IsReverseLookupZone)|$($_.DynamicUpdate)" } }
        $z | Should -Be 'Primary|True|True|Secure'
    }
    It 'resolves the PTR of <address> to <name>' -ForEach @(
        @{ address = '10.0.2.15'; name = 'labdc01.lab.test' }, @{ address = '10.0.2.50'; name = 'app01.lab.test' }
        @{ address = '10.0.2.51'; name = 'files01.lab.test' }, @{ address = '10.0.2.52'; name = 'print01.lab.test' }
    ) {
        @(Get-Answer $address 'PTR') | Should -Be @($name)
    }
}

Describe 'the zone dump' {
    It 'lists the five lab records with their values' {
        $dump = Invoke-Command -Session $Session -ScriptBlock {
            Get-DnsServerResourceRecord -ZoneName 'lab.test' | Where-Object { $_.HostName -in 'app01', 'files01', 'print01', 'files', 'intranet' } |
                ForEach-Object { '{0} {1} {2}' -f $_.HostName, $_.RecordType, $(if ($_.RecordType -eq 'A') { $_.RecordData.IPv4Address.IPAddressToString } else { $_.RecordData.HostNameAlias }) } | Sort-Object
        }
        @($dump) | Should -Be @('app01 A 10.0.2.50', 'files CNAME files01.lab.test.', 'files01 A 10.0.2.51', 'intranet CNAME app01.lab.test.', 'print01 A 10.0.2.52')
    }
    It 'forwards names outside the lab to the network resolver in lab.json' {
        $f = Invoke-Command -Session $Session -ScriptBlock { (Get-DnsServerForwarder).IPAddress.IPAddressToString }
        @($f) | Should -Contain $script:cfg.network.forwarder
    }
}

Describe 'the DNS script run again' {
    It 'changes nothing and counts every record as unchanged' {
        $r = Invoke-Command -Session $Session -ScriptBlock { & 'C:\LabKit\guest\Dns.ps1' -ConfigPath 'C:\LabKit\data\lab.json' }
        $r.Changed | Should -BeFalse
        $r.Summary | Should -BeLike 'created 0, updated 0, unchanged *'
        @($r.Checks | Where-Object Status -NE 'Verified') | Should -HaveCount 0
    }
    It 'repairs a record that was changed by hand, and says it updated one' {
        Invoke-Command -Session $Session -ScriptBlock {
            Get-DnsServerResourceRecord -ZoneName 'lab.test' -Name 'print01' -RRType A | Remove-DnsServerResourceRecord -ZoneName 'lab.test' -Force
            Add-DnsServerResourceRecordA -ZoneName 'lab.test' -Name 'print01' -IPv4Address '10.0.2.99'
        }
        @(Get-Answer 'print01.lab.test' 'A') | Should -Be @('10.0.2.99')
        $r = Invoke-Command -Session $Session -ScriptBlock { & 'C:\LabKit\guest\Dns.ps1' -ConfigPath 'C:\LabKit\data\lab.json' }
        $r.Changed | Should -BeTrue
        $r.Summary | Should -BeLike 'created * updated 1, unchanged *'
        @(Get-Answer 'print01.lab.test' 'A') | Should -Be @('10.0.2.52')
    }
}
