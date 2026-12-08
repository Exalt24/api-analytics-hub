# Starts the API the way railway.json does (one uvicorn process, default settings) against the local load test database, hidden, with its logs in $LogDir.
# Usage: powershell -File loadtest\start_api.ps1 [-LogDir <folder>] [-Port 8000] [-PoolMax 10]
# Stop it with: Stop-Process -Id (Get-Content <LogDir>\api.pid)
param([string]$LogDir = "$PSScriptRoot\out", [int]$Port = 8000)
$root = Split-Path $PSScriptRoot -Parent
New-Item -ItemType Directory -Force $LogDir | Out-Null
$env:DATABASE_URL = "postgresql://analytics:analytics@127.0.0.1:5433/analytics"
$env:DASHBOARD_ORIGIN = "http://localhost:3100"
if (-not $env:CREDENTIAL_KEYS) { $env:CREDENTIAL_KEYS = "1:" + (& "$root\.venv\Scripts\python.exe" -c "from app.crypto import generate_key; print(generate_key())") }
$p = Start-Process -FilePath "$root\.venv\Scripts\python.exe" -ArgumentList "-m", "uvicorn", "app.api.main:app", "--host", "127.0.0.1", "--port", $Port `
    -WorkingDirectory $root -WindowStyle Hidden -PassThru -RedirectStandardOutput "$LogDir\api.out.log" -RedirectStandardError "$LogDir\api.err.log"
$p.Id | Set-Content "$LogDir\api.pid"
for ($i = 0; $i -lt 100; $i++) {
    Start-Sleep -Milliseconds 300
    try { if ((Invoke-WebRequest "http://127.0.0.1:$Port/ready" -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200) { "api up, pid $($p.Id)"; exit 0 } } catch {}
}
"api did not become ready; see $LogDir\api.err.log"; exit 1
