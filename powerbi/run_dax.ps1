# LIFESPAN: permanent (the DAX runner behind powerbi/check_model.py; Windows only, needs Power BI Desktop)
<#
Runs DAX queries against the model a running Power BI Desktop has open, and prints the results as JSON.

    run_dax.ps1 -Queries '{"total":"EVALUATE ROW(\"n\", COUNTROWS(Snapshot))"}'
    run_dax.ps1 -List        prints the port of every Desktop model that is open, newest first
    run_dax.ps1 -Roles StoreAnalyst -Queries ...    the same queries as a member of that role only
    run_dax.ps1 -Tmsl '{"refresh":{"type":"full","objects":[{"database":"<name>"}]}}'    run one TMSL command

Desktop starts a private Analysis Services instance for each open file and writes its port to msmdsrv.port.txt next to the model's data. The port changes
on every start, so it is read from the newest msmdsrv process rather than typed.
#>
param([string]$Queries = "", [int]$Port = 0, [switch]$List, [string]$Roles = "", [string]$Tmsl = "")

$ErrorActionPreference = "Stop"

function Get-ModelPorts {
    $out = @()
    foreach ($p in (Get-CimInstance Win32_Process -Filter "Name='msmdsrv.exe'" | Sort-Object CreationDate -Descending)) {
        if ($p.CommandLine -match '-s "([^"]+)"') {
            $file = Join-Path $Matches[1] "msmdsrv.port.txt"
            if (Test-Path $file) {
                $port = (Get-Content $file -Encoding Unicode -Raw).Trim()
                if ($port -match '^\d+$') { $out += [pscustomobject]@{ Port = [int]$port; Pid = $p.ProcessId } }
            }
        }
    }
    return $out
}

if ($List) {
    Get-ModelPorts | ConvertTo-Json -Compress
    exit 0
}

if ($Port -eq 0) {
    $found = Get-ModelPorts
    if (-not $found) { throw "no Power BI Desktop model is open" }
    $Port = $found[0].Port
}

$pkg = Get-AppxPackage Microsoft.MicrosoftPowerBIDesktop
if (-not $pkg) { throw "Power BI Desktop (Microsoft Store build) is not installed on this machine" }
$bin = Join-Path $pkg.InstallLocation "bin"
# Desktop 2.160 ships a newer Microsoft.Identity.Client than the one the client library was built against, so a missing assembly is resolved by name from the same folder.
$resolve = [scriptblock]::Create('param($s, $e) $f = Join-Path "' + $bin + '" ((($e.Name -split ",")[0]) + ".dll"); if (Test-Path $f) { [Reflection.Assembly]::LoadFrom($f) }')
[AppDomain]::CurrentDomain.add_AssemblyResolve([ResolveEventHandler]$resolve)
Add-Type -Path (Join-Path $bin "Microsoft.PowerBI.AdomdClient.dll")

# -Roles opens the connection as a member of those model roles only (comma separated), which is how row-level security is tested without Power BI service.
$source = "Data Source=localhost:$Port"
if ($Roles) { $source += ";Roles=$Roles" }
$conn = New-Object Microsoft.AnalysisServices.AdomdClient.AdomdConnection($source)
$conn.Open()
if ($Tmsl) {
    # -Tmsl runs one TMSL command (for example a full refresh of the open model) and prints nothing else.
    $cmd = $conn.CreateCommand()
    $cmd.CommandText = $Tmsl
    [void]$cmd.ExecuteNonQuery()
    $conn.Close()
    exit 0
}
$results = [ordered]@{}
try {
    $queryTable = $Queries | ConvertFrom-Json
    foreach ($prop in $queryTable.PSObject.Properties) {
        $cmd = $conn.CreateCommand()
        $cmd.CommandText = $prop.Value
        $reader = $cmd.ExecuteReader()
        $rows = New-Object System.Collections.ArrayList
        while ($reader.Read()) {
            $row = [ordered]@{}
            for ($i = 0; $i -lt $reader.FieldCount; $i++) {
                $v = $reader.GetValue($i)
                if ($v -is [DateTime]) { $v = $v.ToString("yyyy-MM-dd") }
                if ($v -is [DBNull]) { $v = $null }
                $row[$reader.GetName($i)] = $v
            }
            [void]$rows.Add($row)
        }
        $reader.Close()
        $results[$prop.Name] = $rows
    }
}
finally {
    $conn.Close()
}
$results | ConvertTo-Json -Depth 6 -Compress
