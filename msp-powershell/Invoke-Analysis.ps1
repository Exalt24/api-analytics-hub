#Requires -Version 7.0
<#
.SYNOPSIS
    Runs PSScriptAnalyzer over the module and its tests with the repo's settings and exits 1 when it reports anything at all.
.DESCRIPTION
    Each file is analysed on its own. PSScriptAnalyzer 1.25.0 sometimes throws a null reference on a file it analysed fine a moment before (seen on Windows and on the Linux runner, a
    different file each time), so a file that throws is tried again, up to three times in all; a file that throws all three times is reported as AnalyzerFailed and fails the run.
    A finding is never retried: only a throw is.
#>
[CmdletBinding()]
param()
Import-Module PSScriptAnalyzer -ErrorAction Stop
$settings = Join-Path $PSScriptRoot 'PSScriptAnalyzerSettings.psd1'
$findings = [System.Collections.Generic.List[object]]::new()
$files = @(Get-ChildItem -Path $PSScriptRoot -Recurse -File | Where-Object { $_.Extension -in '.ps1', '.psm1', '.psd1' } | Sort-Object FullName)
$retries = 0
foreach ($file in $files) {
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        try {
            $result = @(Invoke-ScriptAnalyzer -Path $file.FullName -Settings $settings -ErrorAction Stop)
            foreach ($f in $result) { $findings.Add($f) }
            break
        }
        catch {
            if ($attempt -lt 3) { $retries++; continue }
            $detail = ($_.Exception.GetType().FullName + ': ' + $_.Exception.Message) -replace '\s+', ' '
            $findings.Add([pscustomobject]@{ RuleName = 'AnalyzerFailed'; ScriptPath = $file.FullName; Line = 0; Message = $detail })
        }
    }
}
foreach ($f in $findings) { Write-Output ('{0} {1}:{2} {3}' -f $f.RuleName, (Resolve-Path -Relative $f.ScriptPath), $f.Line, $f.Message) }
Write-Output ('PSScriptAnalyzer {0}: {1} finding(s) over {2} file(s), {3} analyzer retry(ies)' -f (Get-Module PSScriptAnalyzer).Version, $findings.Count, $files.Count, $retries)
if ($findings.Count -gt 0) { exit 1 }
exit 0
