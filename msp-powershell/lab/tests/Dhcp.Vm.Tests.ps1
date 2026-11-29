#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# LOCAL ONLY: reads the DHCP server back from the running Windows Server guest. There is no second machine on the scope's network, so nothing here claims a lease.
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', '')]
param(
    [Parameter(Mandatory)]$Session,
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][securestring]$Password,
    [string]$LogDirectory
)

BeforeAll {
    $script:dhcp = Invoke-Command -Session $Session -ScriptBlock {
        $scope = Get-DhcpServerv4Scope -ScopeId 10.20.30.0
        $options = Get-DhcpServerv4OptionValue -ScopeId 10.20.30.0
        [pscustomobject]@{
            Role = (Get-WindowsFeature -Name DHCP).Installed
            Service = (Get-Service -Name DHCPServer).Status.ToString()
            Authorized = @(Get-DhcpServerInDC | ForEach-Object { "$($_.DnsName)|$($_.IPAddress.IPAddressToString)" })
            Scope = "$($scope.Name)|$($scope.SubnetMask)|$($scope.StartRange)|$($scope.EndRange)|$($scope.State)|$($scope.LeaseDuration.TotalHours)"
            Router = @(($options | Where-Object OptionId -EQ 3).Value)
            Dns = @(($options | Where-Object OptionId -EQ 6).Value)
            Domain = @(($options | Where-Object OptionId -EQ 15).Value)
            Exclusions = @(Get-DhcpServerv4ExclusionRange -ScopeId 10.20.30.0 | ForEach-Object { "$($_.StartRange)-$($_.EndRange)" })
            Reservations = @(Get-DhcpServerv4Reservation -ScopeId 10.20.30.0 | ForEach-Object { "$($_.Name)|$($_.IPAddress)|$($_.ClientId)" })
            Leases = @(Get-DhcpServerv4Lease -ScopeId 10.20.30.0 -ErrorAction SilentlyContinue | Where-Object { $_.AddressState -in 'Active', 'ActiveReservation' }).Count
            LeaseRows = @(Get-DhcpServerv4Lease -ScopeId 10.20.30.0 -ErrorAction SilentlyContinue | ForEach-Object { "$($_.IPAddress) $($_.AddressState)" })
            Statistics = (Get-DhcpServerv4ScopeStatistics -ScopeId 10.20.30.0 | ForEach-Object { "free=$($_.Free) inuse=$($_.InUse) reserved=$($_.Reserved)" })
        }
    }
}

Describe 'the DHCP Server role' {
    It 'is installed and its service is running' {
        $script:dhcp.Role | Should -BeTrue
        $script:dhcp.Service | Should -Be 'Running'
    }
    It 'is authorized in Active Directory under the name and address of the domain controller' {
        $script:dhcp.Authorized | Should -Contain 'labdc01.lab.test|10.0.2.15'
    }
}

Describe 'the scope' {
    It 'is the Lab clients scope, 255.255.255.0, 10.20.30.100 to 10.20.30.200, Active, 8 hour lease' {
        $script:dhcp.Scope | Should -Be 'Lab clients|255.255.255.0|10.20.30.100|10.20.30.200|Active|8'
    }
    It 'hands out the router, DNS server and domain name options' {
        $script:dhcp.Router | Should -Be @('10.20.30.1')
        $script:dhcp.Dns | Should -Be @('10.0.2.15')
        $script:dhcp.Domain | Should -Be @('lab.test')
    }
    It 'excludes 10.20.30.150 to 10.20.30.159' {
        $script:dhcp.Exclusions | Should -Be @('10.20.30.150-10.20.30.159')
    }
    It 'reserves 10.20.30.120 for the printer by MAC address' {
        $script:dhcp.Reservations | Should -Be @('printer01|10.20.30.120|00-15-5D-00-00-01')
    }
    It 'has handed out no lease, because no client machine exists on this network' {
        $script:dhcp.Leases | Should -Be 0
    }
    It 'lists the reservation only as an inactive reservation, which is not a lease' {
        $script:dhcp.LeaseRows | Should -Be @('10.20.30.120 InactiveReservation')
    }
    It 'counts the range as 101 addresses less the 10 excluded and the 1 reserved, which leaves 90 free' {
        $script:dhcp.Statistics | Should -Match '^free=90 inuse=\d+ reserved=1$'
    }
}

Describe 'the DHCP script run again' {
    It 'changes nothing and says so' {
        $r = Invoke-Command -Session $Session -ScriptBlock { & 'C:\LabKit\guest\Dhcp.ps1' -ConfigPath 'C:\LabKit\data\lab.json' }
        $r.Changed | Should -BeFalse
        $r.Summary | Should -BeLike 'unchanged; scope 10.20.30.0 is Active*'
    }
    It 'puts back an option someone changed' {
        Invoke-Command -Session $Session -ScriptBlock { Set-DhcpServerv4OptionValue -ScopeId 10.20.30.0 -Router 10.20.30.254 }
        $r = Invoke-Command -Session $Session -ScriptBlock { & 'C:\LabKit\guest\Dhcp.ps1' -ConfigPath 'C:\LabKit\data\lab.json' }
        $r.Changed | Should -BeTrue
        $r.Facts.Router | Should -Be @('10.20.30.1')
    }
}
