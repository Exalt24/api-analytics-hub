# Stops the API that start_api.ps1 started: the process id it wrote to api.pid and the interpreter children of that process, by id, nothing else.
param([string]$LogDir = "$PSScriptRoot\out", [int]$Port = 8000)
$pidFile = "$LogDir\api.pid"
if (Test-Path $pidFile) {
    $launcher = [int](Get-Content $pidFile)
    $children = Get-CimInstance Win32_Process -Filter "ParentProcessId = $launcher" | ForEach-Object { $_.ProcessId }
    foreach ($id in @($children) + @($launcher)) { if ($id) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue } }
    Remove-Item $pidFile
}
Start-Sleep -Milliseconds 500
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) { "port $Port STILL LISTENING" } else { "port $Port is down" }
