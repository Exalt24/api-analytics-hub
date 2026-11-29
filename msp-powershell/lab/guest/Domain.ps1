# Runs INSIDE the guest. Gives the server a static address and promotes it to the first domain controller of a new forest with Install-ADDSForest.
# Idempotent: when the server is already a domain controller of the forest in lab.json it changes nothing and says so. When it promotes, the server restarts a few seconds after this script returns.
[CmdletBinding()]
[OutputType([pscustomobject])]
param(
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][securestring]$SafeModePassword
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'LabConfig.Lib.ps1')
$config = Read-LabConfig -Path $ConfigPath
$net = $config.network
$forest = $config.forest

$system = Get-CimInstance -ClassName Win32_ComputerSystem
$isController = ($system.DomainRole -ge 4)
if ($isController -and $system.Domain -eq $forest.name) {
    return [pscustomobject]@{
        Phase = 'Domain'; Changed = $false; RebootRequired = $false
        Summary = "unchanged: $($system.Name) is already a domain controller of $($forest.name)"
        Facts = [pscustomobject]@{ DomainRole = $system.DomainRole; Domain = $system.Domain }
    }
}
if ($isController) { throw "This server is already a domain controller of $($system.Domain), not $($forest.name). Refusing to promote it again." }

$steps = New-Object System.Collections.Generic.List[string]

# 1. A static address: a domain controller must not take its address from DHCP. The lab network hands the guest 10.0.2.15 already, so the address does not change.
$adapter = Get-NetAdapter -Physical | Where-Object { $_.Status -eq 'Up' } | Select-Object -First 1
if (-not $adapter) { throw 'No network adapter is up.' }
$interface = Get-NetIPInterface -InterfaceIndex $adapter.ifIndex -AddressFamily IPv4
$current = Get-NetIPAddress -InterfaceIndex $adapter.ifIndex -AddressFamily IPv4 | Select-Object -First 1
if ($interface.Dhcp -eq 'Enabled' -or $current.IPAddress -ne $net.address -or $current.PrefixLength -ne $net.prefixLength) {
    Set-NetIPInterface -InterfaceIndex $adapter.ifIndex -Dhcp Disabled
    Get-NetRoute -InterfaceIndex $adapter.ifIndex -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Remove-NetRoute -Confirm:$false
    Get-NetIPAddress -InterfaceIndex $adapter.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue | Remove-NetIPAddress -Confirm:$false
    New-NetIPAddress -InterfaceIndex $adapter.ifIndex -IPAddress $net.address -PrefixLength $net.prefixLength -DefaultGateway $net.gateway | Out-Null
    $steps.Add("static address $($net.address)/$($net.prefixLength) on $($adapter.Name)")
}
Set-DnsClientServerAddress -InterfaceIndex $adapter.ifIndex -ServerAddresses @($net.address, '127.0.0.1')

# 2. The roles. The binaries are in the install image, so no download is needed.
$features = 'AD-Domain-Services', 'DNS', 'GPMC', 'RSAT-AD-Tools', 'RSAT-AD-PowerShell', 'RSAT-DNS-Server'
$missing = @(Get-WindowsFeature -Name $features | Where-Object { -not $_.Installed })
if ($missing.Count -gt 0) {
    $installed = Install-WindowsFeature -Name $features -IncludeManagementTools
    if (-not $installed.Success) { throw 'Install-WindowsFeature did not succeed.' }
    $steps.Add("installed roles and tools: $(($missing | ForEach-Object Name) -join ', ')")
}

# 3. The forest. -NoRebootOnCompletion so this script can return its result; the restart is scheduled below.
Import-Module ADDSDeployment
$null = Test-ADDSForestInstallation -DomainName $forest.name -DomainNetbiosName $forest.netbios -ForestMode $forest.forestMode -DomainMode $forest.domainMode -InstallDns -SafeModeAdministratorPassword $SafeModePassword -WarningAction SilentlyContinue
$promotion = Install-ADDSForest -DomainName $forest.name -DomainNetbiosName $forest.netbios -ForestMode $forest.forestMode -DomainMode $forest.domainMode `
    -InstallDns -CreateDnsDelegation:$false -SafeModeAdministratorPassword $SafeModePassword -NoRebootOnCompletion -Force -WarningAction SilentlyContinue
if ($promotion.Status -notin 'Success', 'SuccessWithWarning') { throw "Install-ADDSForest returned $($promotion.Status): $($promotion.Message)" }
$steps.Add("Install-ADDSForest $($forest.name) returned $($promotion.Status)")
$null = & shutdown.exe /r /t 15 /c 'Lab: finishing the domain controller promotion'
if ($LASTEXITCODE -ne 0) { throw "shutdown.exe could not schedule the restart (exit code $LASTEXITCODE)." }

[pscustomobject]@{
    Phase = 'Domain'; Changed = $true; RebootRequired = $true
    Summary = ($steps -join '; ') + '; restarting to finish'
    Facts = [pscustomobject]@{ PromotionStatus = [string]$promotion.Status; RebootRequired = [bool]$promotion.RebootRequired }
}
