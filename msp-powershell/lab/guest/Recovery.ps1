# Runs INSIDE the guest. Repairs a broken Windows Server the way an escalation call does, with the tools Windows ships:
#   Quick  damages one protected system file on purpose (a copy of the original is kept first), then runs sfc /verifyfile (it must name the file as corrupt), sfc /scanfile (it must repair it from the
#          component store) and reads the file back: the SHA256 must equal the original again. Run twice it starts from the repaired file, so it is safe to run again.
#          The damage REPLACES the file instead of writing into it: a System32 file is a hard link to its copy in WinSxS, so a write into it breaks the store's copy too and sfc then reports that it
#          cannot repair ("source file in store is also corrupted"), which is what the first run of this script did.
#   Dism   DISM /Online /Cleanup-Image /CheckHealth and /ScanHealth, which read the component store and say whether it is repairable; they change nothing.
#   Scan   sfc /scannow over every protected file, with its exit code and the lines it wrote to CBS.log.
# Every output is read from the tool's own words and from the file on disk, never from "the command ran".
[CmdletBinding()]
[OutputType([pscustomobject])]
param(
    [Parameter(Mandatory)][ValidateSet('Quick', 'Dism', 'Scan')][string]$Mode,
    [string[]]$Candidate = @('notepad.exe', 'write.exe', 'mspaint.exe', 'charmap.exe')
)
$ErrorActionPreference = 'Stop'

function Invoke-Tool {
    # Runs a Windows tool through cmd so its output (sfc writes UTF-16) lands in a file, then reads it back as text.
    param([Parameter(Mandatory)][string]$CommandLine)
    $out = Join-Path $env:TEMP ('recovery-' + [guid]::NewGuid().ToString('N') + '.txt')
    $p = Start-Process -FilePath "$env:SystemRoot\System32\cmd.exe" -ArgumentList "/c $CommandLine > `"$out`" 2>&1" -Wait -PassThru -WindowStyle Hidden
    $bytes = if (Test-Path -LiteralPath $out) { [System.IO.File]::ReadAllBytes($out) } else { [byte[]]@() }
    $text = if ($bytes.Length -ge 2 -and $bytes[1] -eq 0) { [System.Text.Encoding]::Unicode.GetString($bytes) } else { [System.Text.Encoding]::UTF8.GetString($bytes) }
    Remove-Item -LiteralPath $out -Force -ErrorAction SilentlyContinue
    [pscustomobject]@{ ExitCode = $p.ExitCode; Text = (($text -replace "`0", '') -replace '\r', '').Trim() }
}

function Get-CbsLine {
    param([Parameter(Mandatory)][datetime]$Since, [string]$Pattern = '\[SR\]')
    $log = Join-Path $env:SystemRoot 'Logs\CBS\CBS.log'
    if (-not (Test-Path -LiteralPath $log)) { return @() }
    $lines = Get-Content -LiteralPath $log -Tail 4000 -ErrorAction SilentlyContinue
    @($lines | Where-Object {
            $_ -match $Pattern -and $_ -match '^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})' -and ([datetime]$Matches[1]) -ge $Since
        })
}

$started = Get-Date
$facts = [System.Collections.Generic.List[object]]::new()
function Add-Fact { param([string]$Name, $Expected, $Observed) $facts.Add([pscustomobject]@{ Name = $Name; Expected = [string]$Expected; Observed = [string]$Observed; Status = $(if ([string]$Expected -ceq [string]$Observed) { 'Verified' } else { 'Mismatch' }) }) }

switch ($Mode) {
    'Quick' {
        $target = $Candidate | ForEach-Object { Join-Path $env:SystemRoot "System32\$_" } | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
        if (-not $target) { throw 'None of the candidate system files exists on this machine.' }
        $keep = 'C:\LabState\recovery'
        $null = New-Item -ItemType Directory -Force -Path $keep
        $kept = Join-Path $keep ((Split-Path $target -Leaf) + '.original')
        $healed = $false
        if (Test-Path -LiteralPath $kept) {
            # A file in System32 is a hard link to its copy in the component store (WinSxS). Writing INTO the file changes the store's copy as well, and then sfc has nothing good to repair from.
            # A run that damaged the file that way (the first version of this script did) is undone by writing the kept original back into the same file, which heals both names.
            if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $kept -Algorithm SHA256).Hash) {
                $null = Invoke-Tool "takeown /f `"$target`""
                $null = Invoke-Tool "icacls `"$target`" /grant Administrators:F"
                $bytes = [System.IO.File]::ReadAllBytes($kept)
                $fs = [System.IO.File]::Open($target, 'Open', 'Write', 'None')
                try { $fs.SetLength(0); $fs.Write($bytes, 0, $bytes.Length); $fs.Flush() } finally { $fs.Dispose() }
                $healed = $true
            }
        }
        $before = Invoke-Tool "sfc /verifyfile=`"$target`""
        if (-not (Test-Path -LiteralPath $kept)) {
            if ($before.Text -notmatch 'did not find any integrity violations') { throw "The file is not intact before the test, so it is not kept as the original: $($before.Text)" }
            Copy-Item -LiteralPath $target -Destination $kept -Force
        }
        $original = (Get-FileHash -LiteralPath $kept -Algorithm SHA256).Hash
        $size = (Get-Item -LiteralPath $kept).Length

        # damage: write a broken copy beside it, then REPLACE the file with it (delete the name, move the copy in). That breaks the hard link, so the component store keeps the good copy.
        $null = Invoke-Tool "takeown /f `"$target`""
        $null = Invoke-Tool "icacls `"$target`" /grant Administrators:F"
        $copy = Join-Path $env:TEMP ('damaged-' + [guid]::NewGuid().ToString('N') + '.bin')
        $bytes = [System.IO.File]::ReadAllBytes($kept)
        [Array]::Clear($bytes, 0, 4096)
        [System.IO.File]::WriteAllBytes($copy, $bytes)
        Remove-Item -LiteralPath $target -Force
        Move-Item -LiteralPath $copy -Destination $target
        $damaged = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash

        $found = Invoke-Tool "sfc /verifyfile=`"$target`""
        $repairStart = Get-Date
        $repair = Invoke-Tool "sfc /scanfile=`"$target`""
        $after = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
        $owner = (Get-Acl -LiteralPath $target).Owner
        $cbs = @(Get-CbsLine -Since $repairStart.AddSeconds(-5) -Pattern ([regex]::Escape((Split-Path $target -Leaf)) + '|Repairing|corrupt'))

        Add-Fact -Name 'file-was-intact-before' -Expected 'True' -Observed ($before.Text -match 'did not find any integrity violations')
        Add-Fact -Name 'damage-changed-the-file' -Expected 'True' -Observed ($damaged -ne $original)
        Add-Fact -Name 'sfc-verifyfile-names-the-damage' -Expected 'True' -Observed (($found.Text -match 'integrity violations') -and ($found.Text -notmatch 'did not find any integrity violations'))
        Add-Fact -Name 'sfc-scanfile-reports-repair' -Expected 'True' -Observed ($repair.Text -match 'successfully repaired')
        Add-Fact -Name 'sha256-equals-the-original' -Expected $original -Observed $after
        Add-Fact -Name 'size-equals-the-original' -Expected $size -Observed (Get-Item -LiteralPath $target).Length
        $bad = @($facts | Where-Object { $_.Status -ne 'Verified' })
        [pscustomobject]@{
            Mode = 'Quick'; Target = $target; HealedFromEarlierRun = $healed; OriginalSha256 = $original; DamagedSha256 = $damaged; RepairedSha256 = $after; OwnerAfter = $owner
            SfcBefore = $before.Text; SfcFound = $found.Text; SfcRepair = $repair.Text; SfcRepairExit = $repair.ExitCode; CbsLines = $cbs
            Facts = $facts.ToArray(); Seconds = [int]((Get-Date) - $started).TotalSeconds
            Summary = "$(Split-Path $target -Leaf): damaged ($($damaged.Substring(0, 12)) vs $($original.Substring(0, 12))), sfc /verifyfile named it, sfc /scanfile repaired it, SHA256 read back $(if ($after -eq $original) { 'equal to the original' } else { 'DIFFERENT' }); $($facts.Count - $bad.Count) of $($facts.Count) facts Verified"
        }
    }
    'Dism' {
        $check = Invoke-Tool 'DISM /Online /Cleanup-Image /CheckHealth'
        $scan = Invoke-Tool 'DISM /Online /Cleanup-Image /ScanHealth'
        Add-Fact -Name 'checkhealth-exit-zero' -Expected '0' -Observed $check.ExitCode
        Add-Fact -Name 'scanhealth-exit-zero' -Expected '0' -Observed $scan.ExitCode
        Add-Fact -Name 'scanhealth-says-no-corruption' -Expected 'True' -Observed ($scan.Text -match 'No component store corruption detected')
        $bad = @($facts | Where-Object { $_.Status -ne 'Verified' })
        [pscustomobject]@{
            Mode = 'Dism'; CheckHealth = $check.Text; ScanHealth = $scan.Text; Facts = $facts.ToArray(); Seconds = [int]((Get-Date) - $started).TotalSeconds
            Summary = "DISM CheckHealth exit $($check.ExitCode), ScanHealth exit $($scan.ExitCode): $(@($scan.Text -split "`n" | Where-Object { $_ -match 'component store|repairable' } | Select-Object -First 2) -join ' ') ($($facts.Count - $bad.Count) of $($facts.Count) facts Verified)"
        }
    }
    'Scan' {
        $run = Invoke-Tool 'sfc /scannow'
        $cbs = @(Get-CbsLine -Since $started.AddSeconds(-5) -Pattern 'Verify complete|Repairing|Cannot repair|corrupt')
        Add-Fact -Name 'sfc-scannow-finds-no-violation-or-repairs-all' -Expected 'True' -Observed ($run.Text -match 'did not find any integrity violations|successfully repaired')
        $bad = @($facts | Where-Object { $_.Status -ne 'Verified' })
        [pscustomobject]@{
            Mode = 'Scan'; ExitCode = $run.ExitCode; Output = $run.Text; CbsLines = $cbs | Select-Object -Last 20; Facts = $facts.ToArray(); Seconds = [int]((Get-Date) - $started).TotalSeconds
            Summary = "sfc /scannow exit $($run.ExitCode) in $([int]((Get-Date) - $started).TotalSeconds) s: $(@($run.Text -split "`n" | Where-Object { $_ -match 'Windows Resource Protection' } | Select-Object -First 1) -join '')"
        }
    }
}
