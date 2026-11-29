# Shared helpers for the Pester tests: the stand-in servers as one process (tests/msp_standin_server.py), a control channel to seed and read them, and sessions built from what they print.
Set-StrictMode -Version Latest

function Get-MspTestRepoRoot {
    return (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
}

function Get-MspTestPython {
    # On Windows 'python3' is often the Microsoft Store stub, so 'python' is tried first there.
    $order = if ($IsWindows) { 'python', 'python3' } else { 'python3', 'python' }
    foreach ($name in @($env:MSP_PYTHON) + $order) {
        if (-not $name) { continue }
        $found = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($found) { return $found.Source }
    }
    throw 'No python found: the tests need the stand-in servers and the oracle. Set MSP_PYTHON.'
}

function Open-MspStandIn {
    $root = Get-MspTestRepoRoot
    $psi = [System.Diagnostics.ProcessStartInfo]::new((Get-MspTestPython))
    foreach ($arg in @('-B', (Join-Path $root 'tests/msp_standin_server.py'))) { $psi.ArgumentList.Add($arg) }
    $psi.WorkingDirectory = $root
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $process = [System.Diagnostics.Process]::Start($psi)
    $task = $process.StandardOutput.ReadLineAsync()
    if (-not $task.Wait(60000)) { $process.Kill(); throw 'The stand-in server did not print its address within 60 seconds.' }
    return [pscustomobject]@{ Process = $process; Info = ($task.Result | ConvertFrom-Json) }
}

function Close-MspStandIn {
    param([Parameter(Mandatory)]$StandIn)
    try { $StandIn.Process.StandardInput.Close() } catch { Write-Verbose 'stdin already closed' }
    if (-not $StandIn.Process.WaitForExit(8000)) { $StandIn.Process.Kill() }
}

function Invoke-MspControl {
    param([Parameter(Mandatory)]$StandIn, [Parameter(Mandatory)][string]$Path, $Body = @{})
    Invoke-RestMethod -Method POST -Uri ($StandIn.Info.control + $Path) -ContentType 'application/json' -Body (ConvertTo-Json -InputObject $Body -Depth 12 -Compress)
}

function Get-MspStandInState {
    param([Parameter(Mandatory)]$StandIn)
    Invoke-RestMethod -Method GET -Uri ($StandIn.Info.control + '/control/state')
}

function Send-MspWorld {
    param([Parameter(Mandatory)]$StandIn, $Alerts = @(), $Devices = @(), $Tickets = @())
    $null = Invoke-MspControl -StandIn $StandIn -Path '/control/seed' -Body @{ alerts = @($Alerts); devices = @($Devices); tickets = @($Tickets) }
}

function Get-MspTestCredential {
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingConvertToSecureStringWithPlainText', '')]
    param([Parameter(Mandatory)][string]$User, [Parameter(Mandatory)][string]$Secret)
    [pscredential]::new($User, (ConvertTo-SecureString -String $Secret -AsPlainText -Force))
}

function Get-MspTestNinjaSession {
    param([Parameter(Mandatory)]$StandIn, [switch]$Management)
    $cred = Get-MspTestCredential -User $StandIn.Info.ninja_client_id -Secret $StandIn.Info.ninja_client_secret
    if ($Management) {
        $null = Invoke-MspControl -StandIn $StandIn -Path '/control/config' -Body @{ ninja_scopes = @('monitoring', 'management') }
        return Connect-NinjaOne -BaseUrl $StandIn.Info.ninja -Credential $cred -Scope 'monitoring management'
    }
    Connect-NinjaOne -BaseUrl $StandIn.Info.ninja -Credential $cred
}

function Send-MspSeed {
    param([Parameter(Mandatory)]$StandIn, [Parameter(Mandatory)][hashtable]$World)
    $null = Invoke-MspControl -StandIn $StandIn -Path '/control/seed' -Body $World
}

function Get-MspTestGraphSession {
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingConvertToSecureStringWithPlainText', '')]
    param([Parameter(Mandatory)]$StandIn)
    Connect-MspGraph -BaseUrl $StandIn.Info.graph -Token (ConvertTo-SecureString -String $StandIn.Info.graph_token -AsPlainText -Force)
}

function Get-MspTestCwSession {
    param([Parameter(Mandatory)]$StandIn)
    Connect-ConnectWise -ApiUrl $StandIn.Info.connectwise -CompanyId $StandIn.Info.cw_company -ClientId $StandIn.Info.cw_client_id `
        -Credential (Get-MspTestCredential -User $StandIn.Info.cw_public_key -Secret $StandIn.Info.cw_private_key)
}

function Invoke-MspOracle {
    param([Parameter(Mandatory)][ValidateSet('triage', 'remediate', 'onboard', 'offboard', 'undo-offboard', 'window', 'patch', 'inventory', 'report')][string]$Kind, [Parameter(Mandatory)]$World)
    $file = Join-Path ([System.IO.Path]::GetTempPath()) ("msp-oracle-{0}.json" -f [guid]::NewGuid().ToString('N'))
    try {
        Set-Content -LiteralPath $file -Value (ConvertTo-Json -InputObject $World -Depth 12) -Encoding utf8
        $text = & (Get-MspTestPython) -B (Join-Path (Get-MspTestRepoRoot) 'tests/msp_powershell_oracle.py') $Kind $file
        if ($LASTEXITCODE -ne 0) { throw "The oracle failed with exit code $LASTEXITCODE." }
        return ConvertFrom-Json -InputObject ($text -join "`n") -NoEnumerate -DateKind String
    }
    finally { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
}

function Get-MspTestSecureString {
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingConvertToSecureStringWithPlainText', '')]
    param([Parameter(Mandatory)][string]$Text)
    ConvertTo-SecureString -String $Text -AsPlainText -Force
}
