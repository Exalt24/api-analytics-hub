#Requires -Version 7.0
<#
.SYNOPSIS
    Runs the Pester 5 tests of the MspAutomation module and prints one line per failed test, a count line, and exits 1 when any test failed.
.PARAMETER Path
    A test file or folder. Defaults to this folder.
.PARAMETER Detailed
    Print every test as it runs.
#>
[CmdletBinding()]
param(
    [string]$Path = $PSScriptRoot,
    [switch]$Detailed
)
Set-StrictMode -Version Latest
Import-Module Pester -MinimumVersion 5.5.0 -MaximumVersion 5.99.99 -ErrorAction Stop
$config = New-PesterConfiguration
$config.Run.Path = $Path
$config.Run.PassThru = $true
$config.Output.Verbosity = if ($Detailed) { 'Detailed' } else { 'None' }
$result = Invoke-Pester -Configuration $config
foreach ($test in $result.Failed) { Write-Output ('FAILED ' + $test.ExpandedPath) }
foreach ($container in $result.FailedContainers) { Write-Output ('FAILED CONTAINER ' + $container.Item) }
Write-Output ('Pester {0}: passed {1}, failed {2}, skipped {3}, not run {4}' -f (Get-Module Pester).Version, $result.PassedCount, $result.FailedCount, $result.SkippedCount, $result.NotRunCount)
if ($result.FailedCount -gt 0 -or $result.FailedContainersCount -gt 0 -or $result.PassedCount -eq 0) { exit 1 }
exit 0
