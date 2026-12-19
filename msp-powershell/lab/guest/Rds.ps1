# Runs INSIDE the guest. Sets up the Remote Desktop Session Host role on the Windows Server the way an escalation call does, with the tools Windows ships, and reads every setting back:
#   Install-WindowsFeature RDS-RD-Server (the session host role), then Get-WindowsFeature for its install state and whether a restart is pending.
#   The RDP-Tcp listener is set through the TerminalServices WMI provider (network level authentication required, minimum encryption level High) and read back from the same class.
#   The session limits (disconnected session 60 minutes, idle session 120 minutes) are written to the policy keys the Group Policy setting writes and read back.
# This is a session host on one server. No connection broker deployment, no collection and no licence server were created, so none of them is claimed.
[CmdletBinding()]
[OutputType([pscustomobject])]
param(
    [int]$DisconnectedMinutes = 60,
    [int]$IdleMinutes = 120
)
$ErrorActionPreference = 'Stop'
$started = Get-Date
$facts = [System.Collections.Generic.List[object]]::new()
function Add-Fact { param([string]$Name, $Expected, $Observed) $facts.Add([pscustomobject]@{ Name = $Name; Expected = [string]$Expected; Observed = [string]$Observed; Status = $(if ([string]$Expected -ceq [string]$Observed) { 'Verified' } else { 'Mismatch' }) }) }

$install = Install-WindowsFeature -Name RDS-RD-Server -IncludeManagementTools
$feature = Get-WindowsFeature -Name RDS-RD-Server
Add-Fact -Name 'install-succeeded' -Expected 'True' -Observed $install.Success
Add-Fact -Name 'feature-install-state' -Expected 'Installed' -Observed $feature.InstallState

$tsNamespace = 'root\cimv2\TerminalServices'
$listener = Get-CimInstance -Namespace $tsNamespace -ClassName Win32_TSGeneralSetting -Filter "TerminalName='RDP-Tcp'"
$null = Invoke-CimMethod -InputObject $listener -MethodName SetUserAuthenticationRequired -Arguments @{ UserAuthenticationRequired = [uint32]1 }
$null = Invoke-CimMethod -InputObject $listener -MethodName SetEncryptionLevel -Arguments @{ MinEncryptionLevel = [uint32]3 }
$listener = Get-CimInstance -Namespace $tsNamespace -ClassName Win32_TSGeneralSetting -Filter "TerminalName='RDP-Tcp'"
Add-Fact -Name 'nla-required' -Expected '1' -Observed $listener.UserAuthenticationRequired
Add-Fact -Name 'min-encryption-level-high' -Expected '3' -Observed $listener.MinEncryptionLevel

$policy = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services'
$null = New-Item -Path $policy -Force
Set-ItemProperty -Path $policy -Name MaxDisconnectionTime -Type DWord -Value ($DisconnectedMinutes * 60000)
Set-ItemProperty -Path $policy -Name MaxIdleTime -Type DWord -Value ($IdleMinutes * 60000)
$read = Get-ItemProperty -Path $policy
Add-Fact -Name 'disconnected-limit-minutes' -Expected $DisconnectedMinutes -Observed ($read.MaxDisconnectionTime / 60000)
Add-Fact -Name 'idle-limit-minutes' -Expected $IdleMinutes -Observed ($read.MaxIdleTime / 60000)

$module = Get-Module -ListAvailable -Name RemoteDesktop | Select-Object -First 1
$bad = @($facts | Where-Object { $_.Status -ne 'Verified' })
# A pending restart makes sfc refuse to run ("a system repair is pending"), so the restart the install asks for is taken here, 15 seconds after this answer is sent.
$reboot = ([string]$install.RestartNeeded -eq 'Yes')
if ($reboot) {
    $null = & shutdown.exe /r /t 15 /c 'Lab: finishing the Remote Desktop Session Host install'
    if ($LASTEXITCODE -ne 0) { throw "shutdown.exe could not schedule the restart (exit code $LASTEXITCODE)." }
}
[pscustomobject]@{
    Mode = 'SessionHost'; RebootRequired = $reboot; RestartNeeded = [string]$install.RestartNeeded; FeatureState = [string]$feature.InstallState
    RemoteDesktopModule = $(if ($module) { [string]$module.Version } else { '' }); ModuleCommands = $(if ($module) { @((Get-Command -Module RemoteDesktop -ErrorAction SilentlyContinue).Name).Count } else { 0 })
    Facts = $facts.ToArray(); Seconds = [int]((Get-Date) - $started).TotalSeconds
    Summary = "RDS-RD-Server $($feature.InstallState) (restart needed: $($install.RestartNeeded)), NLA required, encryption level High, disconnected limit $DisconnectedMinutes min and idle limit $IdleMinutes min read back; $($facts.Count - $bad.Count) of $($facts.Count) facts Verified"
}
