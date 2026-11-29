# Runs INSIDE the guest. Installs the DHCP Server role, authorizes it in Active Directory, and creates the scope in lab.json with its options, an exclusion range and a reservation.
# Then reads all of it back. Idempotent: whatever already matches is left alone. The guest has no second machine on the scope's network, so no client ever asks this server for a lease and
# the result never claims one; what it proves is the configuration and the authorization.
[CmdletBinding()]
[OutputType([pscustomobject])]
param([Parameter(Mandatory)][string]$ConfigPath)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'LabConfig.Lib.ps1')
$config = Read-LabConfig -Path $ConfigPath
$scope = $config.dhcp.scope
$actions = New-Object System.Collections.Generic.List[string]

if (-not (Get-WindowsFeature -Name DHCP).Installed) {
    $result = Install-WindowsFeature -Name DHCP -IncludeManagementTools
    if (-not $result.Success) { throw 'Install-WindowsFeature DHCP did not succeed.' }
    $actions.Add('installed the DHCP Server role')
}
Import-Module DhcpServer
if (-not (Get-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\ServerManager\Roles\12' -Name ConfigurationState -ErrorAction SilentlyContinue) -or
    (Get-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\ServerManager\Roles\12').ConfigurationState -ne 2) {
    Add-DhcpServerSecurityGroup -ErrorAction SilentlyContinue
    Set-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\ServerManager\Roles\12' -Name ConfigurationState -Value 2
    Restart-Service -Name DHCPServer
    $actions.Add('created the DHCP Administrators and DHCP Users groups, marked the post-install configuration done')
}

$dnsName = "$($config.computerName.ToLowerInvariant()).$($config.forest.name)"
$authorized = @(Get-DhcpServerInDC | Where-Object { $_.IPAddress.IPAddressToString -eq $config.network.address })
if ($authorized.Count -eq 0) {
    Add-DhcpServerInDC -DnsName $dnsName -IPAddress $config.network.address
    $actions.Add("authorized $dnsName ($($config.network.address)) in Active Directory")
}

$octets = [System.BitConverter]::GetBytes([uint32](([uint64]4294967295 -shl (32 - [int]$scope.prefixLength)) -band 4294967295))
[array]::Reverse($octets)
$mask = $octets -join '.'
$have = Get-DhcpServerv4Scope -ScopeId $scope.network -ErrorAction SilentlyContinue
if (-not $have) {
    Add-DhcpServerv4Scope -Name $scope.name -StartRange $scope.startRange -EndRange $scope.endRange -SubnetMask $mask -LeaseDuration ([timespan]::FromHours([int]$scope.leaseHours)) -State Active
    $actions.Add("scope $($scope.network)/$($scope.prefixLength) ($($scope.startRange) to $($scope.endRange))")
}
else {
    $drift = ($have.StartRange.IPAddressToString -ne $scope.startRange) -or ($have.EndRange.IPAddressToString -ne $scope.endRange) -or ($have.Name -ne $scope.name) -or ($have.LeaseDuration.TotalHours -ne [int]$scope.leaseHours) -or ($have.State -ne 'Active')
    if ($drift) {
        Set-DhcpServerv4Scope -ScopeId $scope.network -Name $scope.name -StartRange $scope.startRange -EndRange $scope.endRange -LeaseDuration ([timespan]::FromHours([int]$scope.leaseHours)) -State Active
        $actions.Add('scope settings corrected')
    }
}

$options = Get-DhcpServerv4OptionValue -ScopeId $scope.network -ErrorAction SilentlyContinue
$routerNow = @(($options | Where-Object { $_.OptionId -eq 3 }).Value)
$dnsNow = @(($options | Where-Object { $_.OptionId -eq 6 }).Value)
$domainNow = @(($options | Where-Object { $_.OptionId -eq 15 }).Value)
if (($routerNow -join ',') -ne $scope.router -or ($dnsNow -join ',') -ne $scope.dnsServer -or ($domainNow -join ',') -ne $scope.domainName) {
    Set-DhcpServerv4OptionValue -ScopeId $scope.network -Router $scope.router -DnsServer $scope.dnsServer -DnsDomain $scope.domainName -Force
    $actions.Add("options router $($scope.router), DNS $($scope.dnsServer), domain $($scope.domainName)")
}

foreach ($x in $config.dhcp.exclusions) {
    $found = @(Get-DhcpServerv4ExclusionRange -ScopeId $scope.network | Where-Object { $_.StartRange.IPAddressToString -eq $x.start -and $_.EndRange.IPAddressToString -eq $x.end })
    if ($found.Count -eq 0) { Add-DhcpServerv4ExclusionRange -ScopeId $scope.network -StartRange $x.start -EndRange $x.end; $actions.Add("exclusion $($x.start) to $($x.end)") }
}
foreach ($res in $config.dhcp.reservations) {
    $found = @(Get-DhcpServerv4Reservation -ScopeId $scope.network -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress.IPAddressToString -eq $res.ipAddress })
    if ($found.Count -eq 0) { Add-DhcpServerv4Reservation -ScopeId $scope.network -IPAddress $res.ipAddress -ClientId $res.clientId -Name $res.name -Description $res.description; $actions.Add("reservation $($res.name) $($res.ipAddress) for $($res.clientId)") }
}

# The read back, each fact from a fresh query.
$readScope = Get-DhcpServerv4Scope -ScopeId $scope.network
$readOptions = Get-DhcpServerv4OptionValue -ScopeId $scope.network
$readExclusions = @(Get-DhcpServerv4ExclusionRange -ScopeId $scope.network)
$readReservations = @(Get-DhcpServerv4Reservation -ScopeId $scope.network)
$readAuth = @(Get-DhcpServerInDC)
$facts = [pscustomobject]@{
    Authorized  = @($readAuth | ForEach-Object { "$($_.DnsName) $($_.IPAddress.IPAddressToString)" })
    Scope       = "$($readScope.Name) $($readScope.ScopeId) $($readScope.SubnetMask) $($readScope.StartRange) to $($readScope.EndRange) state $($readScope.State) lease $($readScope.LeaseDuration)"
    State       = [string]$readScope.State
    Router      = @(($readOptions | Where-Object { $_.OptionId -eq 3 }).Value)
    DnsServer   = @(($readOptions | Where-Object { $_.OptionId -eq 6 }).Value)
    DomainName  = @(($readOptions | Where-Object { $_.OptionId -eq 15 }).Value)
    Exclusions  = @($readExclusions | ForEach-Object { "$($_.StartRange) to $($_.EndRange)" })
    Reservations = @($readReservations | ForEach-Object { "$($_.Name) $($_.IPAddress) $($_.ClientId)" })
    # A reservation is listed by Get-DhcpServerv4Lease as InactiveReservation until a client takes it: that is not a lease, so only a client holding an address counts.
    Leases      = @(Get-DhcpServerv4Lease -ScopeId $scope.network -ErrorAction SilentlyContinue | Where-Object { $_.AddressState -in 'Active', 'ActiveReservation' }).Count
    ReservationEntries = @(Get-DhcpServerv4Lease -ScopeId $scope.network -ErrorAction SilentlyContinue | ForEach-Object { "$($_.IPAddress) $($_.AddressState)" })
}
[pscustomobject]@{
    Phase = 'Dhcp'; Changed = ($actions.Count -gt 0)
    Summary = "$(if ($actions.Count -eq 0) { 'unchanged' } else { $actions.Count.ToString() + ' change(s)' }); scope $($scope.network) is $($facts.State), $($facts.Exclusions.Count) exclusion(s), $($facts.Reservations.Count) reservation(s), authorized in AD: $($facts.Authorized.Count -gt 0), leases handed out: $($facts.Leases) (no client machine exists on this network)"
    Actions = $actions.ToArray(); Facts = $facts
}
