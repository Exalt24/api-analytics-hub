#Requires -Version 7.0
# Runs INSIDE the guest, under PowerShell 7 on Windows Server: the four actions of Invoke-MspWindowsAction, each with a reading of the machine before and after, taken with commands that do not go
# through the module. A fault is made first (a service stopped, old files written, a DNS record removed, the clock moved), then the action runs for real, then the effect is read back.
# Prints one JSON document (or writes it to -OutFile). Nothing here is mocked: the module is the one in the repository, copied into the guest.
# It runs from a scheduled task of the domain administrator, like an agent running on the machine, because the module's -ComputerName path opens a second remoting connection with the
# caller's own Kerberos logon, which a Basic authentication session from the host does not have.
[CmdletBinding()]
[OutputType([string])]
param(
    [string]$ModulePath = 'C:\MspAutomation\MspAutomation\MspAutomation.psd1',
    [string]$Zone = 'lab.test',
    [string]$OutFile
)
$ErrorActionPreference = 'Stop'
Import-Module -Name $ModulePath -Force

function Invoke-WindowsShell {
    # Windows PowerShell 5.1 for the DnsServer and w32tm reads, so the readings never pass through the module under test.
    param([Parameter(Mandatory)][string]$Command)
    $text = & powershell.exe -NoProfile -NonInteractive -Command $Command 2>&1 | Out-String
    return $text.Trim()
}
function Get-ServiceReading([string]$Name) {
    $svc = Get-CimInstance -ClassName Win32_Service -Filter "Name='$Name'"
    [pscustomobject]@{ State = $svc.State; ProcessId = [int]$svc.ProcessId }
}
$report = [ordered]@{
    Computer = $env:COMPUTERNAME; PowerShell = $PSVersionTable.PSVersion.ToString(); IsWindows = [bool]$IsWindows
    OperatingSystem = (Get-CimInstance Win32_OperatingSystem).Caption; Module = (Get-Module MspAutomation).Version.ToString()
    Started = (Get-Date).ToUniversalTime().ToString('o'); Actions = @()
}
$actions = New-Object System.Collections.Generic.List[object]

# restart-service 1: a running service is restarted (a new process).
Start-Service -Name Spooler -ErrorAction SilentlyContinue
$before = Get-ServiceReading 'Spooler'
$r = Invoke-MspWindowsAction -Action restart-service -Service Spooler -Confirm:$false
$after = Get-ServiceReading 'Spooler'
$actions.Add([ordered]@{ Name = 'restart-service (running service)'; Result = $r; Before = $before; After = $after
        Verified = ($r.Succeeded -and $before.State -eq 'Running' -and $after.State -eq 'Running' -and $after.ProcessId -ne $before.ProcessId)
        Evidence = "Spooler was $($before.State) as process $($before.ProcessId); afterwards $($after.State) as process $($after.ProcessId)" })

# restart-service 2: a stopped service is brought back, the case the 'service-stopped' rule is for.
Stop-Service -Name Spooler -Force
$before = Get-ServiceReading 'Spooler'
$r = Invoke-MspWindowsAction -Action restart-service -Service spooler -Confirm:$false
$after = Get-ServiceReading 'Spooler'
$actions.Add([ordered]@{ Name = 'restart-service (stopped service, name given in lower case)'; Result = $r; Before = $before; After = $after
        Verified = ($r.Succeeded -and $before.State -eq 'Stopped' -and $after.State -eq 'Running')
        Evidence = "Spooler was $($before.State); afterwards $($after.State) as process $($after.ProcessId)" })

# restart-service 3: the same action over PowerShell remoting (the module's -ComputerName path), here from the server to itself through the WinRM listener.
$before = Get-ServiceReading 'Spooler'
$r = Invoke-MspWindowsAction -Action restart-service -Service Spooler -ComputerName "$($env:COMPUTERNAME).$Zone" -Confirm:$false
$after = Get-ServiceReading 'Spooler'
$actions.Add([ordered]@{ Name = 'restart-service (through Invoke-Command -ComputerName)'; Result = $r; Before = $before; After = $after
        Verified = ($r.Succeeded -and $after.State -eq 'Running' -and $after.ProcessId -ne $before.ProcessId)
        Evidence = "Spooler process $($before.ProcessId) became $($after.ProcessId) through remoting" })

# clear-temp-files: 30 files older than 7 days and 5 recent ones in the Windows temp folder; the old ones must go and the recent ones must stay.
$folder = Join-Path $env:windir 'Temp\MspLabClearTest'
if (Test-Path $folder) { Remove-Item $folder -Recurse -Force }
$null = New-Item -ItemType Directory -Path $folder
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
foreach ($i in 1..35) {
    $bytes = [byte[]]::new(262144)
    $rng.GetBytes($bytes)
    $file = Join-Path $folder ('f{0:D2}.tmp' -f $i)
    [System.IO.File]::WriteAllBytes($file, $bytes)
    if ($i -le 30) { (Get-Item $file).LastWriteTime = (Get-Date).AddDays(-10) }
}
$count = { @(Get-ChildItem -LiteralPath $folder -File -Force) }
$old = { @(& $count | Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-7) }) }
$beforeFiles = @(& $count).Count; $beforeOld = @(& $old).Count; $beforeBytes = (& $count | Measure-Object Length -Sum).Sum
$beforeFree = (Get-PSDrive -Name C).Free
$r = Invoke-MspWindowsAction -Action clear-temp-files -Confirm:$false
$afterFiles = @(& $count).Count; $afterOld = @(& $old).Count; $afterBytes = (& $count | Measure-Object Length -Sum).Sum
$afterFree = (Get-PSDrive -Name C).Free
$actions.Add([ordered]@{ Name = 'clear-temp-files'; Result = $r
        Before = [ordered]@{ Files = $beforeFiles; OlderThan7Days = $beforeOld; Bytes = $beforeBytes; FreeBytesOnC = $beforeFree }
        After = [ordered]@{ Files = $afterFiles; OlderThan7Days = $afterOld; Bytes = $afterBytes; FreeBytesOnC = $afterFree }
        Verified = ($r.Succeeded -and $beforeFiles -eq 35 -and $beforeOld -eq 30 -and $afterFiles -eq 5 -and $afterOld -eq 0)
        Evidence = "$beforeFiles files ($beforeOld older than 7 days, $beforeBytes bytes) before; $afterFiles files ($afterOld older, $afterBytes bytes) after; the module said: $($r.Detail)" })
Remove-Item $folder -Recurse -Force -ErrorAction SilentlyContinue

# reset-dns: the guest's own A record is removed from the zone and a name is cached; the action must clear the cache and register the record again.
$hostName = $env:COMPUTERNAME.ToLowerInvariant()
$null = Invoke-WindowsShell "Get-DnsServerResourceRecord -ZoneName $Zone -Name $hostName -RRType A -ErrorAction SilentlyContinue | Remove-DnsServerResourceRecord -ZoneName $Zone -Force"
$null = Resolve-DnsName -Name "app01.$Zone" -Type A -DnsOnly
$recordIsThere = { (Invoke-WindowsShell "@(Get-DnsServerResourceRecord -ZoneName $Zone -Name $hostName -RRType A -ErrorAction SilentlyContinue).Count") -eq '1' }
$cacheHas = { @(Get-DnsClientCache -Entry "app01.$Zone" -ErrorAction SilentlyContinue).Count -gt 0 }
$beforeRecord = & $recordIsThere; $beforeCache = & $cacheHas
$r = Invoke-MspWindowsAction -Action reset-dns -Confirm:$false
$deadline = (Get-Date).AddSeconds(90)
do { $afterRecord = & $recordIsThere; if ($afterRecord) { break }; Start-Sleep -Seconds 3 } while ((Get-Date) -lt $deadline)
$afterCache = & $cacheHas
$actions.Add([ordered]@{ Name = 'reset-dns'; Result = $r
        Before = [ordered]@{ OwnARecordInZone = $beforeRecord; Cached = $beforeCache }
        After = [ordered]@{ OwnARecordInZone = $afterRecord; Cached = $afterCache }
        Verified = ($r.Succeeded -and -not $beforeRecord -and $beforeCache -and $afterRecord -and -not $afterCache)
        Evidence = "before: A record for $hostName.$Zone in the zone $beforeRecord, app01 cached $beforeCache; after: record $afterRecord, app01 cached $afterCache" })

# resync-time: the lab has no reachable time source (the guest can reach only the host's gateway address, and the host's UDP port 123 belongs to its own Windows Time service), so w32tm cannot
# resync and the action must say so. The clock is moved 3 minutes back first so there is something to correct, and moved forward again afterwards.
$null = Invoke-WindowsShell 'w32tm /config /syncfromflags:manual /manualpeerlist:10.0.2.2 /update'
Set-Date -Adjust (New-TimeSpan -Minutes -3) | Out-Null
$clockBefore = (Get-Date).ToUniversalTime()
$r = Invoke-MspWindowsAction -Action resync-time -Confirm:$false
$clockAfter = (Get-Date).ToUniversalTime()
Set-Date -Adjust (New-TimeSpan -Minutes 3) | Out-Null
$null = Invoke-WindowsShell 'w32tm /config /syncfromflags:domhier /update'
$actions.Add([ordered]@{ Name = 'resync-time (no time source reachable)'; Result = $r
        Before = [ordered]@{ ClockUtc = $clockBefore.ToString('o') }; After = [ordered]@{ ClockUtc = $clockAfter.ToString('o'); SecondsElapsed = [math]::Round(($clockAfter - $clockBefore).TotalSeconds, 1) }
        Verified = ((-not $r.Succeeded) -and $r.Detail -match 'did not resync')
        Evidence = "w32tm could not resync and the module reported Succeeded $($r.Succeeded); w32tm said: $($r.Detail -replace '\s+', ' ')" })

$report.Actions = $actions.ToArray()
$report.Finished = (Get-Date).ToUniversalTime().ToString('o')
$report.AllVerified = (@($actions | Where-Object { -not $_.Verified }).Count -eq 0)
$json = $report | ConvertTo-Json -Depth 8
if ($OutFile) { Set-Content -LiteralPath $OutFile -Value $json -Encoding utf8 } else { $json }
