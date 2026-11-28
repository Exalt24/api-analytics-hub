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
$findings = [System.Collections.Generic.List[object]]::new()
$files = @(Get-ChildItem -Path $PSScriptRoot -Recurse -File | Where-Object { $_.Extension -in '.ps1', '.psm1', '.psd1' } | Sort-Object FullName)
foreach ($file in $files) {
    # One file at a time, so a file the analyzer itself cannot read is named instead of hiding the rest.
    try {
        foreach ($f in @(Invoke-ScriptAnalyzer -Path $file.FullName -Settings $settings)) { $findings.Add($f) }
    }
    catch {
        $detail = ($_.Exception.GetType().FullName + ': ' + $_.Exception.Message + ' | ' + $_.ScriptStackTrace) -replace '\s+', ' '
        $findings.Add([pscustomobject]@{ RuleName = 'AnalyzerFailed'; ScriptPath = $file.FullName; Line = 0; Message = $detail })
    }
}
foreach ($f in $findings) { Write-Output ('{0} {1}:{2} {3}' -f $f.RuleName, (Resolve-Path -Relative $f.ScriptPath), $f.Line, $f.Message) }
Write-Output ('PSScriptAnalyzer {0}: {1} finding(s) over {2} file(s)' -f (Get-Module PSScriptAnalyzer).Version, $findings.Count, $files.Count)
if ($findings.Count -gt 0) { exit 1 }
exit 0
