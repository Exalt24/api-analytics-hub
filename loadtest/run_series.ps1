# One load test series against a running API: machine details, then for each concurrency level (and each repeat) a k6 run of loadtest/read_mix.js with the API process,
# the k6 process and the Postgres container CPU time measured over the same window, and the statements Postgres spent its time on (pg_stat_statements).
#
#   powershell -File loadtest\run_series.ps1 -K6 <path to k6.exe> [-Port 8000] [-LevelList 1,10,50] [-Duration 30] [-Repeats 3] [-Container api-analytics-hub-db-1]
#
# Run it against the database made by seed_load.py and the API started by start_api.ps1. Nothing here changes data.
param(
    [Parameter(Mandatory = $true)][string]$K6,
    [int]$Port = 8000,
    [string]$LevelList = "1,10,50",   # a string, because `powershell -File` does not split 1,10,50 into an array and would read it as the number 11050
    [int]$Duration = 30,
    [int]$Repeats = 3,
    [string]$Container = "api-analytics-hub-db-1"
)
$Levels = @($LevelList -split ',' | ForEach-Object { [int]$_ })
if (($Levels | Measure-Object -Maximum).Maximum -gt 200) { "refusing a level above 200 clients"; exit 2 }
$root = Split-Path $PSScriptRoot -Parent
$py = "$root\.venv\Scripts\python.exe"
# the venv's python.exe is a launcher that starts the real interpreter as a child, so the process to measure is the one that owns the listening socket
$ApiPid = (Get-NetTCPConnection -LocalPort $Port -State Listen | Select-Object -First 1).OwningProcess
$BaseUrl = "http://127.0.0.1:$Port"

# memory guard: the machine's free RAM is read before every run; under 30 percent the next run does not start and the series ends (the caller then stops everything)
function Get-RamFreePercent {
    $o = Get-CimInstance Win32_OperatingSystem
    [int][math]::Round(100 * $o.FreePhysicalMemory / $o.TotalVisibleMemorySize)
}

function Get-DbCpuSeconds {
    $line = docker exec $Container cat /sys/fs/cgroup/cpu.stat 2>$null | Select-String '^usage_usec'
    if ($line) { [double]($line.ToString().Split(' ')[1]) / 1e6 } else { [double]::NaN }
}

$os = Get-CimInstance Win32_OperatingSystem
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
"machine   : $($cpu.Name.Trim()), $($cpu.NumberOfCores) cores / $($cpu.NumberOfLogicalProcessors) threads, $([math]::Round($os.TotalVisibleMemorySize / 1MB, 1)) GB RAM, $($os.Caption) build $($os.BuildNumber)"
"docker    : $(docker info --format '{{.ServerVersion}} with {{.NCPU}} CPUs and {{.MemTotal}} bytes for the VM')"
"python    : $(& $py --version) | $(& $py -c 'import uvicorn, fastapi, asyncpg; print(\"uvicorn\", uvicorn.__version__, \"fastapi\", fastapi.__version__, \"asyncpg\", asyncpg.__version__)')"
"k6        : $((& $K6 version) -join ' ')"
& $py "$PSScriptRoot\db_facts.py"
"api       : single uvicorn process, pid $ApiPid, pool max 10 (app/db.py default), $BaseUrl"
"run       : $($Levels -join ', ') concurrent clients, $Duration s each, $Repeats repeats, no think time, every seeded tenant's viewer key, mix 30% kpis 7d / 30% 30d / 20% 90d / 10% runs / 10% connections"
"started   : $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz')"

# warm up: pages and plans are cached before anything is counted
$null = & $K6 run --quiet -e VUS=10 -e DURATION=10s -e BASE=$BaseUrl "$PSScriptRoot\read_mix.js" 2>&1
"warm-up   : 10 clients for 10 s, not counted"

for ($r = 1; $r -le $Repeats; $r++) {
    foreach ($v in $Levels) {
        $free = Get-RamFreePercent
        if ($free -lt 30) { "STOPPED: machine RAM free is $free percent (limit 30), the series ends here"; exit 3 }
        "ram free : $free percent before repeat $r, $v clients"
        & $py "$PSScriptRoot\pg_top.py" --reset | Out-Null
        $api = Get-Process -Id $ApiPid
        $apiCpu0 = $api.TotalProcessorTime.TotalSeconds
        $db0 = Get-DbCpuSeconds
        $t0 = Get-Date
        $outFile = [System.IO.Path]::GetTempFileName()
        $proc = Start-Process -FilePath $K6 -ArgumentList "run", "--quiet", "-e", "VUS=$v", "-e", "DURATION=${Duration}s", "-e", "BASE=$BaseUrl", "$PSScriptRoot\read_mix.js" `
            -NoNewWindow -PassThru -Wait -RedirectStandardOutput $outFile
        $wall = ((Get-Date) - $t0).TotalSeconds
        $k6Cpu = $proc.TotalProcessorTime.TotalSeconds
        $apiCpu = (Get-Process -Id $ApiPid).TotalProcessorTime.TotalSeconds - $apiCpu0
        $dbCpu = (Get-DbCpuSeconds) - $db0
        "`n--- repeat $r, $v clients, $Duration s ---"
        Get-Content $outFile
        Remove-Item $outFile
        "  cpu seconds over the $([math]::Round($wall, 1)) s window: api process $([math]::Round($apiCpu, 1)) (of $([math]::Round($wall, 1)) for one core), k6 $([math]::Round($k6Cpu, 1)), postgres container $([math]::Round($dbCpu, 1))"
        if ($r -eq 1) { & $py "$PSScriptRoot\pg_top.py" --limit 4 }
    }
}
"finished  : $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz')"
