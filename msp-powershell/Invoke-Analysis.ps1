#Requires -Version 7.0
<#
.SYNOPSIS
    Runs PSScriptAnalyzer over the module and its tests with the repo's settings and exits 1 when it reports anything at all.
#>
[CmdletBinding()]
param()
Set-StrictMode -Version Latest
Import-Module PSScriptAnalyzer -ErrorAction Stop
$settings = Join-Path $PSScriptRoot 'PSScriptAnalyzerSettings.psd1'
$findings = @(Invoke-ScriptAnalyzer -Path $PSScriptRoot -Recurse -Settings $settings)
foreach ($f in $findings) { Write-Output ('{0} {1}:{2} {3}' -f $f.RuleName, (Resolve-Path -Relative $f.ScriptPath), $f.Line, $f.Message) }
Write-Output ('PSScriptAnalyzer {0}: {1} finding(s) over {2} file(s)' -f (Get-Module PSScriptAnalyzer).Version, $findings.Count, @(Get-ChildItem -Path $PSScriptRoot -Recurse -Include '*.ps1', '*.psm1', '*.psd1').Count)
if ($findings.Count -gt 0) { exit 1 }
exit 0
