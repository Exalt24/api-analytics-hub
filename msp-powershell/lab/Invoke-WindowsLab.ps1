#Requires -Version 7.0
<#
.SYNOPSIS
    Builds, runs and checks the Windows infrastructure lab: a Windows Server 2022 Evaluation guest under QEMU on an ordinary Windows host with no administrator rights, promoted to a domain controller
    with DNS, DHCP and Group Policy, seeded with users, and used to run the MspAutomation module's Windows executor for real.
.DESCRIPTION
    One phase at a time or all of them. Every phase after Install talks to the guest over WinRM (HTTPS, a forwarded local port) and is safe to run again: a guest script reads the state first, changes
    only what differs and says "unchanged" when nothing did. -WhatIf prints what a phase would do and touches nothing.

      Download   the Windows Server 2022 Evaluation ISO (about 5 GB) and a QEMU build, into <LabRoot>/dl and <LabRoot>/qemu. QEMU is unpacked from its installer with 7-Zip, so nothing is installed.
      Install    builds the answer-file disc, creates the disk, boots the installer, waits until WinRM answers. Skipped when the guest is already installed.
      Start      boots an installed guest and waits for WinRM.
      Domain     static address, then Install-ADDSForest for the forest in data/lab.json.
      Dns        A, CNAME and PTR records and the reverse lookup zone.
      Dhcp       the DHCP role, its authorization in Active Directory, a scope with options, an exclusion and a reservation.
      Gpo        the OU tree, the password and lockout policy, the GPOs and their links.
      Users      the seed users and groups from data/lab_users.csv, a drift check and the completion report.
      Migration  seeds a legacy OU tree (staff, groups, two accounts that clash with a move), plans the move into a new OU tree from data/lab_migration.yaml (the dry run), applies it with a journal and
                 reads every moved account back. Starts from a clean seed, so it is safe to run again. Leaves the accounts migrated; the VM tests undo and remove them.
      Recovery   repairs a broken Windows Server with the tools Windows ships: damages one protected system file on purpose (a copy is kept), names it with sfc /verifyfile, repairs it with sfc /scanfile from the component
                 store and reads the file back (SHA256 equal to the original); then DISM /CheckHealth and /ScanHealth on the component store. -FullScan adds sfc /scannow over every protected file.
      Executor   copies the MspAutomation module into the guest with PowerShell 7 and runs Invoke-MspWindowsAction's four actions (five scenarios) for real, with readings before and after, then the remediation runbook against stand-in NinjaOne and ConnectWise servers.
      Verify     runs the Pester tests in lab/tests against the running guest.
      Stop       shuts the guest down.
      Rds        installs the Remote Desktop Session Host role, requires network level authentication on the RDP listener, sets the encryption level and the session limits, and reads each back (no connection broker or collection).
      All        Download, Install, Domain, Dns, Dhcp, Gpo, Users, Migration, Recovery, Rds, Executor, Verify.
.PARAMETER Phase
    One or more phases.
.PARAMETER LabRoot
    The folder for the ISO, the disk and the logs. Large files; keep it out of the repository. Defaults to $env:WINDOWS_LAB_ROOT, else ~/windows-lab.
.PARAMETER SecretFile
    A one-line file holding the lab Administrator password (at least 12 characters), kept out of git. Defaults to $env:WINDOWS_LAB_SECRET_FILE, else <repo>/.secrets/windows_lab_admin.txt.
.PARAMETER Accelerator
    whpx (Windows Hypervisor Platform, fast) or tcg (software emulation, very slow).
.EXAMPLE
    ./Invoke-WindowsLab.ps1 -Phase Download -WhatIf
.EXAMPLE
    ./Invoke-WindowsLab.ps1 -Phase All -LabRoot D:\lab -SecretFile D:\lab\admin.txt
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)][ValidateSet('Download', 'Install', 'Start', 'Domain', 'Dns', 'Dhcp', 'Gpo', 'Users', 'Migration', 'Recovery', 'Rds', 'Executor', 'Verify', 'Stop', 'All')][string[]]$Phase,
    [string]$LabRoot = $(if ($env:WINDOWS_LAB_ROOT) { $env:WINDOWS_LAB_ROOT } else { Join-Path $HOME 'windows-lab' }),
    [string]$SecretFile = $(if ($env:WINDOWS_LAB_SECRET_FILE) { $env:WINDOWS_LAB_SECRET_FILE } else { Join-Path $PSScriptRoot '../../.secrets/windows_lab_admin.txt' }),
    [ValidateSet('whpx', 'tcg')][string]$Accelerator = 'whpx',
    [ValidateRange(2048, 65536)][int]$MemoryMb = 6144,
    [ValidateRange(1, 32)][int]$Cpus = 4,
    [ValidateRange(1, 600)][int]$InstallTimeoutMinutes = 180,
    [switch]$KeepDisk,
    [switch]$FullScan
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'WindowsLab.Lib.ps1')

$isoUrl = 'https://go.microsoft.com/fwlink/p/?LinkID=2195280&clcid=0x409&culture=en-us&country=US'
$qemuIndexUrl = 'https://qemu.weilnetz.de/w64/'
$config = Read-LabConfig -Path (Join-Path $PSScriptRoot 'data/lab.json')
$settings = [pscustomobject]@{
    SecretFile = $SecretFile; Accelerator = $Accelerator; MemoryMb = $MemoryMb; Cpus = $Cpus; InstallTimeoutMinutes = $InstallTimeoutMinutes; KeepDisk = [bool]$KeepDisk; FullScan = [bool]$FullScan
}
$paths = [pscustomobject]@{
    Download  = Join-Path $LabRoot 'dl'
    Qemu      = Join-Path $LabRoot 'qemu'
    Vm        = Join-Path $LabRoot 'vm'
    Logs      = Join-Path $LabRoot 'logs'
    Iso       = Join-Path $LabRoot 'dl/SERVER_EVAL_x64FRE_en-us.iso'
    Disk      = Join-Path $LabRoot 'vm/lab.qcow2'
    AnswerIso = Join-Path $LabRoot 'vm/answer.iso'
    Installed = Join-Path $LabRoot 'vm/installed.txt'
    PidFile   = Join-Path $LabRoot 'vm/qemu.pid'
}
$qemuExe = Join-Path $paths.Qemu 'qemu-system-x86_64w.exe'
$qemuImg = Join-Path $paths.Qemu 'qemu-img.exe'
$script:LabSession = $null
$script:LabStamp = Get-Date -Format 'yyyyMMdd-HHmmss'

function Write-LabStatus {
    [CmdletBinding()]
    param([Parameter(Mandatory)][string]$Message)
    Write-Information ('[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $Message) -InformationAction Continue
}

function Test-LabVmRunning {
    [CmdletBinding()]
    [OutputType([bool])]
    param()
    if (-not (Test-Path -LiteralPath $paths.PidFile)) { return $false }
    $id = [int](Get-Content -LiteralPath $paths.PidFile -TotalCount 1)
    return [bool](Get-Process -Id $id -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -like 'qemu-system*' })
}

function Save-LabResult {
    [CmdletBinding(SupportsShouldProcess)]
    param([Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)]$Result)
    $null = New-Item -ItemType Directory -Force -Path $paths.Logs
    $file = Join-Path $paths.Logs ('{0}-{1}.json' -f $Name, $script:LabStamp)
    if ($PSCmdlet.ShouldProcess($file, 'save the phase result')) { $Result | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $file -Encoding utf8 }
    Write-LabStatus "$Name result saved to $file"
}

$script:WatchdogEvents = [System.Collections.Generic.List[string]]::new()

function Invoke-LabVmWatchdog {
    <# QEMU on the Windows Hypervisor Platform now and then stops the guest with "WHPX: Unexpected VP exit code 4" (an unrecoverable exception in a vCPU, seen around a restart of the guest).
       The guest is reset when that happens, and QEMU is started again on the same disk when it is gone altogether. Every intervention is counted in the phase result. #>
    [CmdletBinding(SupportsShouldProcess)]
    param()
    $status = Get-LabVmStatus
    if ($status -eq 'running') { return }
    if (-not $PSCmdlet.ShouldProcess('the guest', "recover it from the state '$status'")) { return }
    if ($status -eq 'paused') {
        $script:WatchdogEvents.Add("$(Get-Date -Format 'HH:mm:ss') paused: system_reset")
        Write-LabStatus 'QEMU paused the guest after a WHPX exit; resetting it.'
        $null = Send-LabMonitorCommand -Command 'system_reset'
        Start-Sleep -Seconds 2
        if ((Get-LabVmStatus) -eq 'paused') { $null = Send-LabMonitorCommand -Command 'cont'; Start-Sleep -Seconds 2 }
        if ((Get-LabVmStatus) -eq 'running') { return }
    }
    $script:WatchdogEvents.Add("$(Get-Date -Format 'HH:mm:ss') ${status}: restart QEMU")
    Write-LabStatus 'QEMU is not running the guest; starting it again on the same disk.'
    if (Test-Path -LiteralPath $paths.PidFile) {
        $old = [int](Get-Content -LiteralPath $paths.PidFile -TotalCount 1)
        Get-Process -Id $old -ErrorAction SilentlyContinue | Stop-Process -Force
        Remove-Item -LiteralPath $paths.PidFile -Force
    }
    if (Test-Path -LiteralPath $paths.Installed) { Start-LabVm } else { Start-LabVm -ForInstall }
}

function Get-LabSession {
    [CmdletBinding()]
    param([switch]$Fresh, [ValidateRange(1, 600)][int]$TimeoutMinutes = 20)
    if (-not $Fresh -and $script:LabSession -and $script:LabSession.State -eq 'Opened') { return $script:LabSession }
    $password = Read-LabSecret -Path $settings.SecretFile
    $endpoints = @((Get-LabGuestEndpoint -Config $config -DomainJoined), (Get-LabGuestEndpoint -Config $config))
    $script:LabSession = Wait-LabGuest -Endpoint $endpoints -Password $password -TimeoutMinutes $TimeoutMinutes -OnPoll { Invoke-LabVmWatchdog }
    return $script:LabSession
}

function Copy-LabKit {
    <# Copies the guest scripts and data into C:\LabKit on the guest. #>
    [CmdletBinding(SupportsShouldProcess)]
    param([Parameter(Mandatory)]$Session)
    if (-not $PSCmdlet.ShouldProcess('C:\LabKit', 'copy the guest scripts and data')) { return }
    Invoke-Command -Session $Session -ScriptBlock { if (Test-Path 'C:\LabKit') { Remove-Item 'C:\LabKit' -Recurse -Force }; $null = New-Item -ItemType Directory -Path 'C:\LabKit' }
    Copy-Item -ToSession $Session -Path (Join-Path $PSScriptRoot 'guest') -Destination 'C:\LabKit\guest' -Recurse -Force
    Copy-Item -ToSession $Session -Path (Join-Path $PSScriptRoot 'data') -Destination 'C:\LabKit\data' -Recurse -Force
}

function Invoke-LabGuestScript {
    <# Runs one guest script from the kit with named parameters and returns its result object. #>
    [CmdletBinding(SupportsShouldProcess)]
    param(
        [Parameter(Mandatory)][string]$Script,
        [hashtable]$Arguments = @{}
    )
    $session = Get-LabSession
    Copy-LabKit -Session $session
    if (-not $PSCmdlet.ShouldProcess($Script, 'run on the guest')) { return $null }
    $scriptName = $Script
    $scriptArguments = $Arguments
    Invoke-Command -Session $session -ScriptBlock {
        $splat = $using:scriptArguments
        & (Join-Path 'C:\LabKit\guest' $using:scriptName) @splat
    }
}

function Invoke-LabPhaseDownload {
    [CmdletBinding(SupportsShouldProcess)]
    param()
    foreach ($d in $paths.Download, $paths.Qemu, $paths.Vm, $paths.Logs) { if ($PSCmdlet.ShouldProcess($d, 'create folder')) { $null = New-Item -ItemType Directory -Force -Path $d } }
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    if (-not (Test-Path -LiteralPath $paths.Iso) -or (Get-Item -LiteralPath $paths.Iso).Length -lt 5000000000) {
        if ($PSCmdlet.ShouldProcess($paths.Iso, "download the Windows Server 2022 Evaluation ISO from $isoUrl")) {
            if ($curl) { & $curl.Source -L -C - --retry 10 --retry-delay 5 -sS -o $paths.Iso $isoUrl; if ($LASTEXITCODE -ne 0) { throw "curl failed with exit code $LASTEXITCODE" } }
            else { Invoke-WebRequest -Uri $isoUrl -OutFile $paths.Iso -Resume }
        }
    }
    else { Write-LabStatus "The ISO is already there ($([math]::Round((Get-Item -LiteralPath $paths.Iso).Length / 1GB, 2)) GB)." }
    if (-not (Test-Path -LiteralPath $qemuExe)) {
        if ($PSCmdlet.ShouldProcess($paths.Qemu, "download QEMU from $qemuIndexUrl and unpack it with 7-Zip")) {
            $index = (Invoke-WebRequest -Uri $qemuIndexUrl).Content
            $setup = [regex]::Matches($index, 'qemu-w64-setup-\d{8}\.exe') | ForEach-Object Value | Sort-Object -Unique | Select-Object -Last 1
            if (-not $setup) { throw 'No QEMU installer is listed on the page.' }
            $installer = Join-Path $paths.Download $setup
            Invoke-WebRequest -Uri ($qemuIndexUrl + $setup) -OutFile $installer
            $sevenZip = (Get-Command 7z -ErrorAction SilentlyContinue).Source
            if (-not $sevenZip) { $sevenZip = @('C:\Program Files\7-Zip\7z.exe', 'C:\Program Files (x86)\7-Zip\7z.exe') | Where-Object { Test-Path $_ } | Select-Object -First 1 }
            if (-not $sevenZip) { throw '7-Zip is needed to unpack the QEMU installer without installing it.' }
            & $sevenZip x -y $installer "-o$($paths.Qemu)" | Out-Null
        }
    }
    if (Test-Path -LiteralPath $qemuExe) { Write-LabStatus ((& (Join-Path $paths.Qemu 'qemu-system-x86_64.exe') --version | Select-Object -First 1)) }
}

function New-LabIsoImage {
    <# Builds an ISO9660/Joliet image from a folder with the Windows IMAPI2 file system COM object (no admin rights, no extra tool). #>
    [CmdletBinding(SupportsShouldProcess)]
    param([Parameter(Mandatory)][string]$Folder, [Parameter(Mandatory)][string]$Destination, [string]$VolumeName = 'LABANSWER')
    if (-not $PSCmdlet.ShouldProcess($Destination, "build an ISO from $Folder")) { return }
    if (-not ('LabIsoWriter' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
public static class LabIsoWriter {
    public static void Write(string path, object comStream, int blockSize, int blockCount) {
        IStream source = (IStream)comStream;
        byte[] buffer = new byte[blockSize];
        IntPtr read = Marshal.AllocHGlobal(4);
        try {
            using (FileStream target = File.Create(path)) {
                for (int i = 0; i < blockCount; i++) {
                    source.Read(buffer, blockSize, read);
                    target.Write(buffer, 0, blockSize);
                }
            }
        } finally { Marshal.FreeHGlobal(read); }
    }
}
'@
    }
    $image = New-Object -ComObject IMAPI2FS.MsftFileSystemImage
    $image.FileSystemsToCreate = 3
    $image.VolumeName = $VolumeName
    $image.Root.AddTree($Folder, $false)
    $result = $image.CreateResultImage()
    [LabIsoWriter]::Write($Destination, $result.ImageStream, $result.BlockSize, $result.TotalBlocks)
}

function Start-LabVm {
    [CmdletBinding(SupportsShouldProcess)]
    param([switch]$ForInstall)
    if (Test-LabVmRunning) { Write-LabStatus 'The guest is already running.'; return }
    $arguments = @{ QemuPath = $qemuExe; DiskPath = $paths.Disk; Accelerator = $settings.Accelerator; MemoryMb = $settings.MemoryMb; Cpus = $settings.Cpus; Headless = $true }
    if ($ForInstall) { $arguments.IsoPath = $paths.Iso; $arguments.AnswerIsoPath = $paths.AnswerIso }
    $list = Get-LabQemuArgument @arguments
    $quoted = $list | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }
    if (-not $PSCmdlet.ShouldProcess($qemuExe, "start the guest with $($settings.Accelerator)")) { return }
    $null = New-Item -ItemType Directory -Force -Path $paths.Logs
    $process = Start-Process -FilePath (Join-Path $paths.Qemu 'qemu-system-x86_64.exe') -ArgumentList $quoted -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $paths.Logs 'qemu-stdout.txt') -RedirectStandardError (Join-Path $paths.Logs 'qemu-stderr.txt')
    Set-Content -LiteralPath $paths.PidFile -Value $process.Id
    Write-LabStatus "QEMU started (process $($process.Id), accelerator $($settings.Accelerator))."
}

function Invoke-LabPhaseInstall {
    [CmdletBinding(SupportsShouldProcess)]
    param()
    if (Test-Path -LiteralPath $paths.Installed) { Write-LabStatus 'The guest is already installed: nothing to do.'; return }
    foreach ($f in $paths.Iso, $qemuExe) { if (-not (Test-Path -LiteralPath $f) -and -not $WhatIfPreference) { throw "$f is missing: run -Phase Download first." } }
    $password = Read-LabSecret -Path $settings.SecretFile
    $stage = Join-Path $paths.Vm 'answer'
    $running = Test-LabVmRunning
    if ($running) { Write-LabStatus 'The guest is already running: not rebuilding the answer disc or the disk.' }
    elseif ($PSCmdlet.ShouldProcess($stage, 'write autounattend.xml and Bootstrap.ps1, build the answer disc')) {
        $null = New-Item -ItemType Directory -Force -Path $stage
        Get-LabAnswerFileText -ComputerName $config.computerName -AdminPassword $password | Set-Content -LiteralPath (Join-Path $stage 'autounattend.xml') -Encoding utf8
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'guest/Bootstrap.ps1') -Destination $stage -Force
        if (Test-Path -LiteralPath $paths.AnswerIso) { Remove-Item -LiteralPath $paths.AnswerIso -Force }
        New-LabIsoImage -Folder $stage -Destination $paths.AnswerIso
        Remove-Item -LiteralPath $stage -Recurse -Force
    }
    $keepDisk = $settings.KeepDisk -or $running
    if ($keepDisk -and (Test-Path -LiteralPath $paths.Disk)) { Write-LabStatus 'Keeping the existing disk and continuing the install on it.' }
    elseif ($PSCmdlet.ShouldProcess($paths.Disk, 'create a 40 GB qcow2 disk')) {
        if (Test-Path -LiteralPath $paths.Disk) { Remove-Item -LiteralPath $paths.Disk -Force }
        & $qemuImg create -f qcow2 $paths.Disk 40G | Out-Null
    }
    $started = Get-Date
    Start-LabVm -ForInstall
    if ($WhatIfPreference) { return }
    # The install disc asks "Press any key to boot from CD or DVD" for a few seconds on an empty disk.
    if (-not $keepDisk) { foreach ($i in 1..20) { try { $null = Send-LabMonitorCommand -Command 'sendkey ret' } catch { Write-Verbose $_.Exception.Message }; Start-Sleep -Seconds 2 } }
    Write-LabStatus 'Windows Setup is running; polling WinRM every 15 seconds.'
    $session = Get-LabSession -Fresh -TimeoutMinutes $settings.InstallTimeoutMinutes
    $deadline = (Get-Date).AddMinutes(3)
    do {
        $ready = Invoke-Command -Session $session -ScriptBlock { Test-Path 'C:\lab-ready.txt' }
        if ($ready) { break }
        Start-Sleep -Seconds 5
    } while ((Get-Date) -lt $deadline)
    if (-not $ready) { throw 'WinRM answers but C:\lab-ready.txt is missing: the bootstrap did not finish.' }
    Set-Content -LiteralPath $paths.Installed -Value ('installed ' + (Get-Date -Format 'o'))
    # The disc images are only needed once: detach them by restarting without them.
    $minutes = [math]::Round(((Get-Date) - $started).TotalMinutes, 1)
    Write-LabStatus "The guest is installed and answers on WinRM after $minutes minutes."
    Save-LabResult -Name 'install' -Result ([pscustomobject]@{ Phase = 'Install'; Minutes = $minutes; Accelerator = $settings.Accelerator; MemoryMb = $settings.MemoryMb; Cpus = $settings.Cpus; WatchdogEvents = $script:WatchdogEvents.ToArray() })
}

function Invoke-LabPhaseStart {
    [CmdletBinding(SupportsShouldProcess)]
    param()
    if (-not (Test-Path -LiteralPath $paths.Installed)) { throw 'The guest is not installed: run -Phase Install first.' }
    Start-LabVm
    if ($WhatIfPreference) { return }
    $null = Get-LabSession -Fresh
    Write-LabStatus 'The guest answers on WinRM.'
}

function Invoke-LabPhaseStop {
    [CmdletBinding(SupportsShouldProcess)]
    param()
    if (-not (Test-LabVmRunning)) { Write-LabStatus 'The guest is not running.'; return }
    if (-not $PSCmdlet.ShouldProcess('the guest', 'shut down')) { return }
    try { Invoke-Command -Session (Get-LabSession) -ScriptBlock { Stop-Computer -Force } } catch { Write-Verbose $_.Exception.Message }
    $id = [int](Get-Content -LiteralPath $paths.PidFile -TotalCount 1)
    $null = Wait-Process -Id $id -Timeout 300 -ErrorAction SilentlyContinue
    if (Get-Process -Id $id -ErrorAction SilentlyContinue) { Stop-Process -Id $id -Force }
    Remove-Item -LiteralPath $paths.PidFile -Force
}

function Invoke-LabPhaseDomain {
    [CmdletBinding(SupportsShouldProcess)]
    param()
    $password = Read-LabSecret -Path $settings.SecretFile
    $result = Invoke-LabGuestScript -Script 'Domain.ps1' -Arguments @{ ConfigPath = 'C:\LabKit\data\lab.json'; SafeModePassword = $password }
    if ($WhatIfPreference) { return }
    Write-LabStatus "Domain: $($result.Summary)"
    if ($result.RebootRequired) {
        Write-LabStatus 'The guest restarts to finish the promotion; waiting for it to come back as a domain controller.'
        $script:LabSession = $null
        Start-Sleep -Seconds 20
        $domainEndpoint = Get-LabGuestEndpoint -Config $config -DomainJoined
        $script:LabSession = Wait-LabGuest -Endpoint @($domainEndpoint) -Password $password -TimeoutMinutes 40 -OnPoll { Invoke-LabVmWatchdog }
    }
    $ready = Invoke-LabGuestScript -Script 'Wait-DomainReady.ps1' -Arguments @{ TimeoutMinutes = 20 }
    Write-LabStatus "Domain read back: $($ready.Summary)"
    $result = [pscustomobject]@{ Phase = 'Domain'; Changed = $result.Changed; Summary = $result.Summary; ReadBack = $ready.Summary; Facts = $ready.Facts; WatchdogEvents = $script:WatchdogEvents.ToArray() }
    Save-LabResult -Name 'domain' -Result $result
}

function Invoke-LabPhaseSimple {
    [CmdletBinding(SupportsShouldProcess)]
    param([Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][string]$Script)
    $result = Invoke-LabGuestScript -Script $Script -Arguments @{ ConfigPath = 'C:\LabKit\data\lab.json' }
    if ($WhatIfPreference) { return }
    Write-LabStatus "${Name}: $($result.Summary)"
    if ($result.PSObject.Properties['Reports']) {
        foreach ($gpoName in @($result.Reports.Keys)) {
            Set-Content -LiteralPath (Join-Path $paths.Logs ('gpo-report-{0}.html' -f $gpoName)) -Value ([string]$result.Reports[$gpoName]) -Encoding utf8
        }
        $result = $result | Select-Object -Property * -ExcludeProperty Reports
    }
    Save-LabResult -Name $Name.ToLowerInvariant() -Result $result
}

function Invoke-LabPhaseUser {
    [CmdletBinding(SupportsShouldProcess)]
    param()
    $result = Invoke-LabGuestScript -Script 'Users.ps1' -Arguments @{ ConfigPath = 'C:\LabKit\data\lab.json'; CsvPath = 'C:\LabKit\data\lab_users.csv' }
    if ($WhatIfPreference) { return }
    Write-LabStatus "Users: $($result.Summary)"
    Save-LabResult -Name 'users' -Result $result
}

function Invoke-LabPhaseMigration {
    [CmdletBinding(SupportsShouldProcess)]
    param()
    $common = @{ SeedPath = 'C:\LabKit\data\lab_migration_seed.json'; MapPath = 'C:\LabKit\data\lab_migration.yaml' }
    $reset = Invoke-LabGuestScript -Script 'Migration.ps1' -Arguments ($common + @{ Mode = 'Unseed' })
    if ($WhatIfPreference) { return }
    Write-LabStatus "Migration, clean start: $($reset.Summary)"
    $seeded = Invoke-LabGuestScript -Script 'Migration.ps1' -Arguments ($common + @{ Mode = 'Seed' })
    Write-LabStatus "Migration: $($seeded.Summary)"
    $plan = Invoke-LabGuestScript -Script 'Migration.ps1' -Arguments ($common + @{ Mode = 'Plan' })
    Write-LabStatus "Migration: $($plan.Summary)"
    foreach ($row in @($plan.Rows | Where-Object { $_.Status -eq 'Conflict' })) { Write-LabStatus "  conflict $($row.Source): $(@($row.Conflicts) -join ' | ')" }
    $applied = Invoke-LabGuestScript -Script 'Migration.ps1' -Arguments ($common + @{ Mode = 'Apply' })
    Write-LabStatus "Migration: $($applied.Summary)"
    $result = [pscustomobject]@{
        Phase = 'Migration'; Reset = $reset.Summary; Seed = $seeded.Summary; PlanSummary = $plan.Summary; Plan = $plan.Rows
        ApplySummary = $applied.Summary; Outcome = $applied.Outcome; Report = ($applied.Report | Select-Object -Property * -ExcludeProperty Rows); ReportRows = $applied.Report.Rows
    }
    Save-LabResult -Name 'migration' -Result $result
}

function Invoke-LabPhaseRecovery {
    [CmdletBinding(SupportsShouldProcess)]
    param()
    $quick = Invoke-LabGuestScript -Script 'Recovery.ps1' -Arguments @{ Mode = 'Quick' }
    if ($WhatIfPreference) { return }
    Write-LabStatus "Recovery: $($quick.Summary)"
    $dism = Invoke-LabGuestScript -Script 'Recovery.ps1' -Arguments @{ Mode = 'Dism' }
    Write-LabStatus "Recovery: $($dism.Summary)"
    $scan = $null
    if ($settings.FullScan) {
        $scan = Invoke-LabGuestScript -Script 'Recovery.ps1' -Arguments @{ Mode = 'Scan' }
        Write-LabStatus "Recovery: $($scan.Summary)"
    }
    Save-LabResult -Name 'recovery' -Result ([pscustomobject]@{ Phase = 'Recovery'; Quick = $quick; Dism = $dism; Scan = $scan })
}

function Invoke-LabPhaseRemoteDesktop {
    [CmdletBinding(SupportsShouldProcess)]
    param()
    $rds = Invoke-LabGuestScript -Script 'Rds.ps1' -Arguments @{}
    if ($WhatIfPreference) { return }
    Write-LabStatus "Rds: $($rds.Summary)"
    $afterRestart = $null
    if ($rds.RebootRequired) {
        Write-LabStatus 'The guest restarts to finish the role install; waiting for it to come back.'
        $script:LabSession = $null
        Start-Sleep -Seconds 20   # fixed-wait-ok: the restart is scheduled 15 s out, so polling earlier would reach the old session, same as the Domain phase
        $password = Read-LabSecret -Path $settings.SecretFile
        $domainEndpoint = Get-LabGuestEndpoint -Config $config -DomainJoined
        $script:LabSession = Wait-LabGuest -Endpoint @($domainEndpoint) -Password $password -TimeoutMinutes 40 -OnPoll { Invoke-LabVmWatchdog }
        $null = Invoke-LabGuestScript -Script 'Wait-DomainReady.ps1' -Arguments @{ TimeoutMinutes = 20 }
        $afterRestart = Invoke-LabGuestScript -Script 'Rds.ps1' -Arguments @{}
        Write-LabStatus "Rds after the restart: $($afterRestart.Summary)"
    }
    Save-LabResult -Name 'rds' -Result ([pscustomobject]@{ Phase = 'Rds'; SessionHost = $rds; AfterRestart = $afterRestart })
}

function Invoke-LabPhaseExecutor {
    [CmdletBinding(SupportsShouldProcess)]
    param()
    . (Join-Path $PSScriptRoot 'Invoke-LabExecutor.ps1')
    $result = Invoke-LabExecutorPhase -Session (Get-LabSession) -Password (Read-LabSecret -Path $settings.SecretFile) -Paths $paths -Config $config -WhatIf:$WhatIfPreference
    if ($WhatIfPreference) { return }
    Save-LabResult -Name 'executor' -Result $result
}

function Invoke-LabPhaseVerify {
    [CmdletBinding(SupportsShouldProcess)]
    param()
    Import-Module Pester -MinimumVersion 5.5.0 -MaximumVersion 5.99.99 -ErrorAction Stop
    $password = Read-LabSecret -Path $settings.SecretFile
    $session = Get-LabSession
    Copy-LabKit -Session $session
    $container = New-PesterContainer -Path (Join-Path $PSScriptRoot 'tests') -Data @{ Session = $session; ConfigPath = (Join-Path $PSScriptRoot 'data/lab.json'); Password = $password; LogDirectory = $paths.Logs }
    $pester = New-PesterConfiguration
    $pester.Run.Container = $container
    $pester.Run.PassThru = $true
    $pester.Output.Verbosity = 'Detailed'
    $null = New-Item -ItemType Directory -Force -Path $paths.Logs
    $pester.TestResult.Enabled = $true
    $pester.TestResult.OutputPath = Join-Path $paths.Logs ('verify-{0}.xml' -f $script:LabStamp)
    if (-not $PSCmdlet.ShouldProcess('the running guest', 'run the VM Pester tests')) { return }
    $run = Invoke-Pester -Configuration $pester
    Write-LabStatus ('VM tests: passed {0}, failed {1}, skipped {2}' -f $run.PassedCount, $run.FailedCount, $run.SkippedCount)
    Save-LabResult -Name 'verify' -Result ([pscustomobject]@{ Phase = 'Verify'; Passed = $run.PassedCount; Failed = $run.FailedCount; Skipped = $run.SkippedCount })
    if ($run.FailedCount -gt 0) { throw "$($run.FailedCount) VM test(s) failed." }
}

$order = if ($Phase -contains 'All') { @('Download', 'Install', 'Domain', 'Dns', 'Dhcp', 'Gpo', 'Users', 'Migration', 'Recovery', 'Rds', 'Executor', 'Verify') } else { @($Phase) }
foreach ($name in $order) {
    Write-LabStatus "Phase $name"
    $timer = [System.Diagnostics.Stopwatch]::StartNew()
    switch ($name) {
        'Download' { Invoke-LabPhaseDownload }
        'Install' { Invoke-LabPhaseInstall }
        'Start' { Invoke-LabPhaseStart }
        'Domain' { Invoke-LabPhaseDomain }
        'Dns' { Invoke-LabPhaseSimple -Name 'Dns' -Script 'Dns.ps1' }
        'Dhcp' { Invoke-LabPhaseSimple -Name 'Dhcp' -Script 'Dhcp.ps1' }
        'Gpo' { Invoke-LabPhaseSimple -Name 'Gpo' -Script 'Gpo.ps1' }
        'Users' { Invoke-LabPhaseUser }
        'Migration' { Invoke-LabPhaseMigration }
        'Recovery' { Invoke-LabPhaseRecovery }
        'Rds' { Invoke-LabPhaseRemoteDesktop }
        'Executor' { Invoke-LabPhaseExecutor }
        'Verify' { Invoke-LabPhaseVerify }
        'Stop' { Invoke-LabPhaseStop }
    }
    Write-LabStatus ('Phase {0} took {1:N1} minutes' -f $name, $timer.Elapsed.TotalMinutes)
}
