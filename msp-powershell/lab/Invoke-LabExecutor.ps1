# The Executor phase of the Windows lab, host side. Dot-sourced by Invoke-WindowsLab.ps1; local only (it needs the running guest).
#   1. PowerShell 7 (the zip from the PowerShell releases) and the MspAutomation module are copied into the guest.
#   2. Executor-Run.ps1 runs the four actions of Invoke-MspWindowsAction there, each with a reading before and after.
#   3. Invoke-MspAlertRemediation runs on the host against the NinjaOne and ConnectWise stand-in servers with an executor that forwards each action to the guest and, only after reading the
#      guest and finding the fault gone, clears the alert on the NinjaOne stand-in the way NinjaOne's own monitor would. The time alert cannot clear (the lab has no reachable time source):
#      the real action reports that it did not resync, the alert stays and a ticket is opened.
function Get-LabPowerShellPackage {
    <# The PowerShell 7 zip for 64 bit Windows: the one in the lab's download folder, or the latest release from the PowerShell project on GitHub. #>
    [CmdletBinding(SupportsShouldProcess)]
    [OutputType([string])]
    param([Parameter(Mandatory)][string]$Folder)
    $existing = Get-ChildItem -LiteralPath $Folder -Filter 'PowerShell-*-win-x64.zip' -ErrorAction SilentlyContinue | Sort-Object Name | Select-Object -Last 1
    if ($existing) { return $existing.FullName }
    if (-not $PSCmdlet.ShouldProcess($Folder, 'download the PowerShell 7 zip from the PowerShell releases on GitHub')) { return '' }
    $release = Invoke-RestMethod -Uri 'https://api.github.com/repos/PowerShell/PowerShell/releases/latest' -Headers @{ 'User-Agent' = 'windows-lab' }
    $asset = $release.assets | Where-Object { $_.name -like 'PowerShell-*-win-x64.zip' } | Select-Object -First 1
    if (-not $asset) { throw 'The latest PowerShell release lists no win-x64 zip.' }
    $target = Join-Path $Folder $asset.name
    Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $target
    return $target
}

function Install-LabPowerShell {
    <# Unpacks the PowerShell 7 zip into C:\Program Files\PowerShell\7 in the guest, the folder the MSI would use, and returns what it did. #>
    [CmdletBinding(SupportsShouldProcess)]
    [OutputType([string])]
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)][string]$ZipPath)
    $have = Invoke-Command -Session $Session -ScriptBlock { Test-Path 'C:\Program Files\PowerShell\7\pwsh.exe' }
    if ($have) { return 'PowerShell 7 was already in the guest' }
    if (-not $PSCmdlet.ShouldProcess('the guest', 'unpack PowerShell 7 from the zip')) { return '' }
    Copy-Item -ToSession $Session -Path $ZipPath -Destination 'C:\LabKit\pwsh.zip' -Force
    Invoke-Command -Session $Session -ScriptBlock {
        $target = 'C:\Program Files\PowerShell\7'
        $null = New-Item -ItemType Directory -Force -Path $target
        Expand-Archive -LiteralPath 'C:\LabKit\pwsh.zip' -DestinationPath $target -Force
        Remove-Item 'C:\LabKit\pwsh.zip' -Force
        & (Join-Path $target 'pwsh.exe') -NoProfile -Command '$PSVersionTable.PSVersion.ToString()'
    }
}

function Invoke-LabGuestPwsh {
    <# Runs a script of the kit under PowerShell 7 in the guest and returns what it printed as text. #>
    [CmdletBinding()]
    [OutputType([string])]
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)][string]$Script, [string[]]$Arguments = @())
    $scriptName = $Script
    $argumentList = @($Arguments)
    $text = Invoke-Command -Session $Session -ScriptBlock {
        $scriptPath = Join-Path 'C:\LabKit\guest' $using:scriptName
        $scriptArguments = @($using:argumentList)
        & 'C:\Program Files\PowerShell\7\pwsh.exe' -NoProfile -NonInteractive -File $scriptPath @scriptArguments
        if ($LASTEXITCODE -ne 0) { throw "pwsh exited with $LASTEXITCODE" }
    }
    return (@($text) -join "`n")
}

function Invoke-LabGuestPwshTask {
    <# Runs a kit script under PowerShell 7 in the guest from a scheduled task of the domain administrator (a proper logon with Kerberos credentials) and returns the JSON the script wrote to a file. #>
    [CmdletBinding(SupportsShouldProcess)]
    [OutputType([string])]
    param(
        [Parameter(Mandatory)]$Session,
        [Parameter(Mandatory)][securestring]$Password,
        [Parameter(Mandatory)][string]$Script,
        [string]$UserName,
        [ValidateRange(1, 120)][int]$TimeoutMinutes = 20
    )
    if (-not $PSCmdlet.ShouldProcess($Script, 'run in the guest from a scheduled task')) { return '' }
    $scriptName = $Script
    $account = $UserName
    $taskPassword = $Password
    $taskMinutes = $TimeoutMinutes
    $text = Invoke-Command -Session $Session -ScriptBlock {
        $taskName = 'LabKitRun'
        $outFile = 'C:\LabKit\task-output.json'
        if (Test-Path $outFile) { Remove-Item $outFile -Force }
        $secret = [System.Net.NetworkCredential]::new('', $using:taskPassword).Password
        $argument = '-NoProfile -NonInteractive -File "C:\LabKit\guest\' + $using:scriptName + '" -OutFile "' + $outFile + '"'
        $action = New-ScheduledTaskAction -Execute 'C:\Program Files\PowerShell\7\pwsh.exe' -Argument $argument
        $null = Register-ScheduledTask -TaskName $taskName -Action $action -User $using:account -Password $secret -RunLevel Highest -Force
        Start-ScheduledTask -TaskName $taskName
        $deadline = (Get-Date).AddMinutes($using:taskMinutes)
        do {
            Start-Sleep -Seconds 3
            $state = (Get-ScheduledTask -TaskName $taskName).State
        } while ($state -ne 'Ready' -and (Get-Date) -lt $deadline)
        $info = Get-ScheduledTaskInfo -TaskName $taskName
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
        if (-not (Test-Path $outFile)) { throw "The task ended (state $state, last result $($info.LastTaskResult)) and wrote no output." }
        Get-Content -LiteralPath $outFile -Raw
    }
    return [string]$text
}

function Set-LabFault {
    <# Puts the guest into the state an alert would describe, so the action has something real to fix. #>
    [CmdletBinding(SupportsShouldProcess)]
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)][ValidateSet('service-stopped', 'disk-low', 'dns-drift', 'time-drift')][string]$Fault)
    if (-not $PSCmdlet.ShouldProcess($Fault, 'create the fault in the guest')) { return }
    Invoke-Command -Session $Session -ScriptBlock {
        switch ($using:Fault) {
            'service-stopped' { Stop-Service -Name Spooler -Force }
            'disk-low' {
                $folder = Join-Path $env:windir 'Temp\MspLabRemediation'
                if (Test-Path $folder) { Remove-Item $folder -Recurse -Force }
                $null = New-Item -ItemType Directory -Path $folder
                $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
                foreach ($i in 1..10) {
                    $bytes = [byte[]]::new(524288); $rng.GetBytes($bytes)
                    $f = Join-Path $folder "old$i.tmp"; [System.IO.File]::WriteAllBytes($f, $bytes); (Get-Item $f).LastWriteTime = (Get-Date).AddDays(-12)
                }
            }
            'dns-drift' {
                Import-Module DnsServer
                Get-DnsServerResourceRecord -ZoneName 'lab.test' -Name $env:COMPUTERNAME.ToLowerInvariant() -RRType A -ErrorAction SilentlyContinue | Remove-DnsServerResourceRecord -ZoneName 'lab.test' -Force
                $null = Resolve-DnsName -Name 'app01.lab.test' -Type A -DnsOnly
            }
            'time-drift' { Set-Date -Adjust (New-TimeSpan -Minutes -3) | Out-Null }
        }
    }
}

function Get-LabRecovery {
    <# Reads the guest for the condition each alert is about, the way a monitor would; returns $true when the fault is gone. #>
    [CmdletBinding()]
    [OutputType([bool])]
    param([Parameter(Mandatory)]$Session, [Parameter(Mandatory)][string]$Action)
    $actionName = $Action
    Invoke-Command -Session $Session -ScriptBlock {
        switch ($using:actionName) {
            'restart-service' { return ((Get-Service -Name Spooler).Status -eq 'Running') }
            'clear-temp-files' {
                $folder = Join-Path $env:windir 'Temp\MspLabRemediation'
                return (@(Get-ChildItem -LiteralPath $folder -File -ErrorAction SilentlyContinue | Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-7) }).Count -eq 0)
            }
            'reset-dns' {
                $deadline = (Get-Date).AddSeconds(90)
                do {
                    $n = @(Get-DnsServerResourceRecord -ZoneName 'lab.test' -Name $env:COMPUTERNAME.ToLowerInvariant() -RRType A -ErrorAction SilentlyContinue).Count
                    if ($n -eq 1) { return $true }
                    Start-Sleep -Seconds 3
                } while ((Get-Date) -lt $deadline)
                return $false
            }
            'resync-time' {
                $deadline = (Get-Date).AddSeconds(30)
                do {
                    $text = (& w32tm.exe /stripchart /computer:10.0.2.2 /samples:1 /dataonly 2>&1 | Out-String)
                    $m = [regex]::Match($text, '(?m)^\d\d:\d\d:\d\d, ([+-]?\d+\.\d+)s')
                    if ($m.Success -and [math]::Abs([double]$m.Groups[1].Value) -lt 5) { return $true }
                    Start-Sleep -Seconds 2
                } while ((Get-Date) -lt $deadline)
                return $false
            }
        }
    }
}

function Invoke-LabExecutorPhase {
    [CmdletBinding(SupportsShouldProcess)]
    param(
        [Parameter(Mandatory)]$Session,
        [Parameter(Mandatory)][securestring]$Password,
        [Parameter(Mandatory)]$Paths,
        [Parameter(Mandatory)]$Config
    )
    $labDirectory = $PSScriptRoot
    $repoRoot = (Resolve-Path (Join-Path $labDirectory '../..')).Path
    $moduleFolder = Join-Path $repoRoot 'msp-powershell/MspAutomation'
    if (-not $PSCmdlet.ShouldProcess('the guest', 'install PowerShell 7, copy the module, run the executor and the remediation runbook')) { return $null }

    Invoke-Command -Session $Session -ScriptBlock { if (Test-Path 'C:\LabKit') { Remove-Item 'C:\LabKit' -Recurse -Force }; $null = New-Item -ItemType Directory -Path 'C:\LabKit' }
    Copy-Item -ToSession $Session -Path (Join-Path $labDirectory 'guest') -Destination 'C:\LabKit\guest' -Recurse -Force
    $package = Get-LabPowerShellPackage -Folder $Paths.Download
    $installNote = Install-LabPowerShell -Session $Session -ZipPath $package
    Invoke-Command -Session $Session -ScriptBlock { if (Test-Path 'C:\MspAutomation') { Remove-Item 'C:\MspAutomation' -Recurse -Force }; $null = New-Item -ItemType Directory -Path 'C:\MspAutomation' }
    Copy-Item -ToSession $Session -Path $moduleFolder -Destination 'C:\MspAutomation\MspAutomation' -Recurse -Force
    $guestVersion = (Invoke-Command -Session $Session -ScriptBlock { & 'C:\Program Files\PowerShell\7\pwsh.exe' -NoProfile -Command '$PSVersionTable.PSVersion.ToString()' }) -join ''

    $guestClockSkew = 0
    try {
        # Part 2: the five actions, directly, from a scheduled task of the domain administrator.
        $account = "$($Config.forest.netbios)\Administrator"
        $direct = (Invoke-LabGuestPwshTask -Session $Session -Password $Password -Script 'Executor-Run.ps1' -UserName $account) | ConvertFrom-Json

        # Part 3: the runbook, with stand-in NinjaOne and ConnectWise on this host and the guest as the machine under management.
        . (Join-Path $repoRoot 'msp-powershell/tests/TestHelpers.ps1')
        Import-Module (Join-Path $moduleFolder 'MspAutomation.psd1') -Force
        $standIn = Open-MspStandIn
        $runbook = New-Object System.Collections.Generic.List[object]
        try {
            $device = @{ id = 1; name = $Config.computerName; nodeClass = 'WINDOWS_SERVER' }
            $computerName = $Config.computerName
            $makeAlert = {
                param($n, $type, $source, $subject)
                @{ uid = ('{0:x8}-aaaa-bbbb-cccc-{0:x12}' -f ($n * 286331153)); deviceId = 1; sourceType = $type; sourceName = $source; subject = $subject; severity = 'MAJOR'; nodeClass = 'WINDOWS_SERVER'; deviceName = $computerName }
            }
            $readings = New-Object System.Collections.Generic.List[object]
            # The executor runs inside the module, where this script's functions are not visible: they are captured as values.
            $runInGuest = ${function:Invoke-LabGuestPwsh}
            $readGuest = ${function:Get-LabRecovery}
            $clearUrl = $standIn.Info.control + '/control/clear-alert'
            $executor = {
                param($Action, $Alert, $Service)
                $arguments = @('-Action', $Action)
                if ($Service) { $arguments += @('-Service', $Service) }
                $text = & $runInGuest -Session $Session -Script 'Executor-Action.ps1' -Arguments $arguments
                $result = $text | ConvertFrom-Json
                $recovered = & $readGuest -Session $Session -Action $Action
                $readings.Add([pscustomobject]@{ Uid = $Alert.uid; Action = $Action; ExecutorSucceeded = [bool]$result.Succeeded; Detail = [string]$result.Detail; FaultGoneWhenReadBack = [bool]$recovered })
                if ($recovered) {
                    $null = Invoke-RestMethod -Method POST -Uri $clearUrl -ContentType 'application/json' -Body (@{ uid = $Alert.uid } | ConvertTo-Json -Compress)
                }
                $result
            }.GetNewClosure()

            foreach ($fault in 'service-stopped', 'disk-low', 'dns-drift', 'time-drift') { Set-LabFault -Session $Session -Fault $fault }
            $guestClockSkew = 3
            $alerts = @(
                (& $makeAlert 1 'CONDITION_WINDOWS_SERVICE_STATE_CHANGED' 'Windows service state' "Service 'Spooler' stopped"),
                (& $makeAlert 2 'CONDITION_AGENT_DISK_FREE_SPACE' 'Disk free space low' 'Free space below 10 percent'),
                (& $makeAlert 3 'CONDITION_DNS' 'DNS check' 'DNS lookup failed'),
                (& $makeAlert 4 'CONDITION_SCRIPT_RESULT' 'NTP drift check' 'Clock offset 180 s'),
                (& $makeAlert 5 'CONDITION_WINDOWS_SERVICE_STATE_CHANGED' 'Windows service state' "Service 'Dhcp' stopped")
            )
            Send-MspWorld -StandIn $standIn -Alerts $alerts -Devices @($device)
            $ninja = Get-MspTestNinjaSession -StandIn $standIn
            $cw = Get-MspTestCwSession -StandIn $standIn
            $run = @(Invoke-MspAlertRemediation -NinjaSession $ninja -ConnectWiseSession $cw -Executor $executor)
            $state = Get-MspStandInState -StandIn $standIn
            $notes = New-Object System.Collections.Generic.List[string]
            foreach ($list in $state.notes.PSObject.Properties.Value) { foreach ($note in $list) { $notes.Add([string]$note.text) } }
            $runbook.Add([pscustomobject]@{ Name = 'one run, five alerts'; Results = $run; Tickets = @($state.tickets | ForEach-Object { $_.summary }); Notes = $notes.ToArray(); Readings = $readings.ToArray() })
        }
        finally { Close-MspStandIn -StandIn $standIn }
    }
    finally {
        # The time fault of the runbook run is still in the guest (nothing could resync it): put the clock forward again.
        if ($guestClockSkew -gt 0) { Invoke-Command -Session $Session -ScriptBlock { Set-Date -Adjust (New-TimeSpan -Minutes 3) | Out-Null } -ErrorAction SilentlyContinue }
    }
    [pscustomobject]@{
        Phase = 'Executor'; PowerShellInGuest = $guestVersion; InstallNote = $installNote
        Summary = "direct actions verified: $(@($direct.Actions | Where-Object Verified).Count) of $(@($direct.Actions).Count); runbook outcomes: " + ((@($runbook | ForEach-Object { $_.Results }) | ForEach-Object { "$($_.Action)=$($_.Outcome)" }) -join ', ')
        Direct = $direct; Runbook = $runbook.ToArray()
    }
}
