#Requires -Version 7.0
# Runs INSIDE the guest under PowerShell 7: one Invoke-MspWindowsAction call for the remediation runbook, whose executor on the host forwards each action here through PowerShell remoting.
# Prints the module's own result (Succeeded, Detail) as JSON so the host can hand it back to Invoke-MspAlertRemediation unchanged.
[CmdletBinding()]
[OutputType([string])]
param(
    [Parameter(Mandatory)][string]$Action,
    [string]$Service,
    [string]$ModulePath = 'C:\MspAutomation\MspAutomation\MspAutomation.psd1'
)
$ErrorActionPreference = 'Stop'
Import-Module -Name $ModulePath -Force
$arguments = @{ Action = $Action; Confirm = $false }
if ($Service) { $arguments.Service = $Service }
Invoke-MspWindowsAction @arguments | ConvertTo-Json -Compress
