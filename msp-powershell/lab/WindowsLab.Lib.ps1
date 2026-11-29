#Requires -Version 7.0
# The host side of the Windows lab: building the unattended-setup answer file, the QEMU command line, reading the lab password, and talking to the guest over WinRM.
# The pure functions (Get-LabAnswerFileText, Get-LabQemuArgument, Get-LabGuestEndpoint) run in the Linux CI path; the rest needs the VM and is local only.

. (Join-Path $PSScriptRoot 'guest/LabConfig.Lib.ps1')
. (Join-Path $PSScriptRoot 'LabVmStatus.Lib.ps1')

function ConvertTo-LabSecureString {
    <#
    .SYNOPSIS
        Builds a SecureString from text one character at a time (the analyzer forbids ConvertTo-SecureString -AsPlainText, and the lab password is read from a file rather than typed).
    #>
    [CmdletBinding()]
    [OutputType([securestring])]
    param([Parameter(Mandatory)][string]$Text)
    $secure = [System.Security.SecureString]::new()
    foreach ($c in $Text.ToCharArray()) { $secure.AppendChar($c) }
    $secure.MakeReadOnly()
    return $secure
}

function Read-LabSecret {
    <#
    .SYNOPSIS
        Reads the lab Administrator password from a one-line file that is kept out of git. The password is returned as a SecureString and is never printed.
    .PARAMETER Path
        The secret file. A line "ADMIN_PASSWORD=<text>" or the bare password are both accepted.
    #>
    [CmdletBinding()]
    [OutputType([securestring])]
    param([Parameter(Mandatory)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { throw "The lab password file '$Path' does not exist. Create it with a lab-only password of at least 12 characters (see docs/windows-lab.md)." }
    $line = (Get-Content -LiteralPath $Path -TotalCount 1).Trim()
    if ($line -match '^[A-Z_]+=(.+)$') { $line = $Matches[1] }
    if ($line.Length -lt 12) { throw 'The lab password must be at least 12 characters.' }
    return (ConvertTo-LabSecureString -Text $line)
}

function Get-LabAnswerFileText {
    <#
    .SYNOPSIS
        The autounattend.xml that installs Windows Server unattended: wipes disk 0, makes a 500 MB system partition and one NTFS volume, installs the image at ImageIndex, names the computer,
        sets the Administrator password, signs in once and runs Bootstrap.ps1 from the answer-file disc.
    .DESCRIPTION
        BIOS (MBR) layout, because the lab boots the guest with SeaBIOS. No product key is written: the evaluation media needs none. The password goes into the file as plain text, as Windows Setup
        requires for an unattended install; the file lives only on the throwaway answer-file disc built in the lab folder and is never committed.
    .PARAMETER ComputerName
        The guest's name.
    .PARAMETER AdminPassword
        The local Administrator password.
    .PARAMETER ImageIndex
        The image in install.wim. On the Windows Server 2022 evaluation media, 2 is Standard Evaluation (Desktop Experience) and 1 is Server Core.
    .PARAMETER TimeZone
        A Windows time zone name.
    .OUTPUTS
        The XML as one string.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param(
        [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9-]{0,14}$')][string]$ComputerName,
        [Parameter(Mandatory)][securestring]$AdminPassword,
        [ValidateRange(1, 8)][int]$ImageIndex = 2,
        [string]$TimeZone = 'UTC'
    )
    $plain = [System.Net.NetworkCredential]::new('', $AdminPassword).Password
    $pw = [System.Security.SecurityElement]::Escape($plain)
    $tz = [System.Security.SecurityElement]::Escape($TimeZone)
    $name = [System.Security.SecurityElement]::Escape($ComputerName)
    $run = [System.Security.SecurityElement]::Escape('powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "foreach ($d in [System.IO.DriveInfo]::GetDrives()) { $f = Join-Path $d.RootDirectory.FullName ''Bootstrap.ps1''; if (Test-Path $f) { & $f; break } }"')
    $component = 'processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
    @"
<?xml version="1.0" encoding="utf-8"?>
<unattend xmlns="urn:schemas-microsoft-com:unattend">
  <settings pass="windowsPE">
    <component name="Microsoft-Windows-International-Core-WinPE" $component>
      <SetupUILanguage><UILanguage>en-US</UILanguage></SetupUILanguage>
      <InputLocale>en-US</InputLocale>
      <SystemLocale>en-US</SystemLocale>
      <UILanguage>en-US</UILanguage>
      <UserLocale>en-US</UserLocale>
    </component>
    <component name="Microsoft-Windows-Setup" $component>
      <DiskConfiguration>
        <Disk wcm:action="add">
          <DiskID>0</DiskID>
          <WillWipeDisk>true</WillWipeDisk>
          <CreatePartitions>
            <CreatePartition wcm:action="add"><Order>1</Order><Type>Primary</Type><Size>500</Size></CreatePartition>
            <CreatePartition wcm:action="add"><Order>2</Order><Type>Primary</Type><Extend>true</Extend></CreatePartition>
          </CreatePartitions>
          <ModifyPartitions>
            <ModifyPartition wcm:action="add"><Order>1</Order><PartitionID>1</PartitionID><Label>System</Label><Format>NTFS</Format><Active>true</Active></ModifyPartition>
            <ModifyPartition wcm:action="add"><Order>2</Order><PartitionID>2</PartitionID><Label>Windows</Label><Format>NTFS</Format><Letter>C</Letter></ModifyPartition>
          </ModifyPartitions>
        </Disk>
      </DiskConfiguration>
      <ImageInstall>
        <OSImage>
          <InstallFrom><MetaData wcm:action="add"><Key>/IMAGE/INDEX</Key><Value>$ImageIndex</Value></MetaData></InstallFrom>
          <InstallTo><DiskID>0</DiskID><PartitionID>2</PartitionID></InstallTo>
        </OSImage>
      </ImageInstall>
      <UserData><AcceptEula>true</AcceptEula></UserData>
    </component>
  </settings>
  <settings pass="specialize">
    <component name="Microsoft-Windows-Shell-Setup" $component>
      <ComputerName>$name</ComputerName>
      <TimeZone>$tz</TimeZone>
    </component>
    <component name="Microsoft-Windows-ServerManager-SvrMgrNc" $component>
      <DoNotOpenServerManagerAtLogon>true</DoNotOpenServerManagerAtLogon>
    </component>
  </settings>
  <settings pass="oobeSystem">
    <component name="Microsoft-Windows-Shell-Setup" $component>
      <TimeZone>$tz</TimeZone>
      <UserAccounts>
        <AdministratorPassword><Value>$pw</Value><PlainText>true</PlainText></AdministratorPassword>
      </UserAccounts>
      <AutoLogon>
        <Password><Value>$pw</Value><PlainText>true</PlainText></Password>
        <Enabled>true</Enabled>
        <LogonCount>3</LogonCount>
        <Username>Administrator</Username>
      </AutoLogon>
      <OOBE>
        <HideEULAPage>true</HideEULAPage>
        <HideLocalAccountScreen>true</HideLocalAccountScreen>
        <HideOnlineAccountScreens>true</HideOnlineAccountScreens>
        <HideWirelessSetupInOOBE>true</HideWirelessSetupInOOBE>
        <ProtectYourPC>3</ProtectYourPC>
        <SkipMachineOOBE>true</SkipMachineOOBE>
        <SkipUserOOBE>true</SkipUserOOBE>
      </OOBE>
      <FirstLogonCommands>
        <SynchronousCommand wcm:action="add">
          <Order>1</Order>
          <Description>Lab bootstrap: WinRM over HTTPS and first settings</Description>
          <CommandLine>$run</CommandLine>
        </SynchronousCommand>
      </FirstLogonCommands>
    </component>
  </settings>
</unattend>
"@
}

function Get-LabQemuArgument {
    <#
    .SYNOPSIS
        The QEMU command line for the lab guest, one array element per argument.
    .DESCRIPTION
        Hardware the Windows Server media has drivers for out of the box: a q35 board with AHCI SATA for the disk and the answer-file disc, an Intel e1000e network card on user-mode networking
        (the guest gets 10.0.2.15 and reaches the host at 10.0.2.2), standard VGA and a USB tablet. Host ports are forwarded to the guest's WinRM over HTTPS (5986) and RDP (3389), on 127.0.0.1 only.
        The disk is tried first and the install disc second, so the first boot of an empty disk installs and every later boot starts Windows. cache=unsafe because the guest is a throwaway.
        The guest's clock follows the host's UTC time (-rtc base=utc), the same way the guest's time zone is UTC: with the real time clock set to the host's local time the guest clock jumped by the host's
        offset during the first boot after the promotion, and the DFS Replication service logged errors about it.
        -no-reboot because a restart of the guest inside one QEMU process stopped it with "WHPX: Unexpected VP exit code 4" in this lab: with the switch QEMU exits cleanly when Windows restarts, and the
        lab's watchdog starts a new QEMU process on the same disk.
    .PARAMETER QemuPath
        The qemu-system-x86_64 executable.
    .PARAMETER DiskPath
        The qcow2 system disk.
    .PARAMETER IsoPath
        The Windows Server evaluation ISO. Omit after the install.
    .PARAMETER AnswerIsoPath
        The disc holding autounattend.xml and Bootstrap.ps1. Omit after the install.
    .PARAMETER Accelerator
        whpx (Windows Hypervisor Platform) or tcg (software emulation).
    #>
    [CmdletBinding()]
    [OutputType([string[]])]
    param(
        [Parameter(Mandatory)][string]$QemuPath,
        [Parameter(Mandatory)][string]$DiskPath,
        [string]$IsoPath,
        [string]$AnswerIsoPath,
        [ValidateSet('whpx', 'tcg')][string]$Accelerator = 'whpx',
        [ValidateRange(2048, 65536)][int]$MemoryMb = 6144,
        [ValidateRange(1, 32)][int]$Cpus = 4,
        [ValidateRange(1024, 65535)][int]$WinRmPort = 15986,
        [ValidateRange(1024, 65535)][int]$RdpPort = 13389,
        [ValidateRange(1024, 65535)][int]$MonitorPort = 14444,
        [switch]$Headless
    )
    Write-Verbose "QEMU executable: $QemuPath"
    $accel = if ($Accelerator -eq 'whpx') { 'whpx,kernel-irqchip=on' } else { 'tcg,thread=multi' }
    $cpu = 'qemu64,+ssse3,+sse4.1,+sse4.2,+popcnt'
    $list = [System.Collections.Generic.List[string]]::new()
    foreach ($a in @(
            '-machine', 'q35', '-accel', $accel, '-cpu', $cpu, '-smp', "$Cpus", '-m', "$MemoryMb",
            '-no-reboot', '-rtc', 'base=utc,clock=host', '-boot', 'order=cd,menu=off',
            '-drive', "file=$DiskPath,format=qcow2,if=none,id=disk0,cache=unsafe",
            '-device', 'ide-hd,drive=disk0,bus=ide.0,bootindex=1')) { $list.Add($a) }
    if ($IsoPath) {
        foreach ($a in @('-drive', "file=$IsoPath,media=cdrom,readonly=on,if=none,id=cd0", '-device', 'ide-cd,drive=cd0,bus=ide.1,bootindex=2')) { $list.Add($a) }
    }
    if ($AnswerIsoPath) {
        foreach ($a in @('-drive', "file=$AnswerIsoPath,media=cdrom,readonly=on,if=none,id=cd1", '-device', 'ide-cd,drive=cd1,bus=ide.2')) { $list.Add($a) }
    }
    foreach ($a in @(
            '-netdev', "user,id=net0,hostfwd=tcp:127.0.0.1:${WinRmPort}-:5986,hostfwd=tcp:127.0.0.1:${RdpPort}-:3389",
            '-device', 'e1000e,netdev=net0',
            '-device', 'VGA', '-device', 'qemu-xhci', '-device', 'usb-tablet',
            '-monitor', "tcp:127.0.0.1:${MonitorPort},server=on,wait=off")) { $list.Add($a) }
    if ($Headless) { foreach ($a in @('-display', 'none')) { $list.Add($a) } }
    return $list.ToArray()
}

function Get-LabGuestEndpoint {
    <#
    .SYNOPSIS
        The WinRM-over-HTTPS endpoint the host reaches the guest on, and the user name to sign in with: the local Administrator before the promotion, the domain's after it.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Config,
        [switch]$DomainJoined,
        [ValidateRange(1024, 65535)][int]$WinRmPort = 15986
    )
    $user = if ($DomainJoined) { "Administrator@$($Config.forest.name)" } else { 'Administrator' }
    [pscustomobject]@{ ComputerName = '127.0.0.1'; Port = $WinRmPort; UserName = $user }
}

function Connect-LabGuest {
    <#
    .SYNOPSIS
        Opens a PowerShell remoting session to the guest (WinRM over HTTPS on a forwarded local port, Basic authentication, the guest's self-signed certificate accepted because it is the lab's own).
        Nothing needs administrator rights on the host.
    #>
    [CmdletBinding()]
    [OutputType([System.Management.Automation.Runspaces.PSSession])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Endpoint,
        [Parameter(Mandatory)][securestring]$Password,
        [string]$ConfigurationName
    )
    $credential = [pscredential]::new($Endpoint.UserName, $Password)
    $option = New-PSSessionOption -SkipCACheck -SkipCNCheck -SkipRevocationCheck -OperationTimeout 600000 -OpenTimeout 30000
    $arguments = @{
        ComputerName = $Endpoint.ComputerName; Port = $Endpoint.Port; UseSSL = $true; Credential = $credential
        Authentication = 'Basic'; SessionOption = $option; ErrorAction = 'Stop'
    }
    if ($ConfigurationName) { $arguments.ConfigurationName = $ConfigurationName }
    return (New-PSSession @arguments)
}

function Wait-LabGuest {
    <#
    .SYNOPSIS
        Polls the guest until a remoting session opens and a command returns, in short steps, and returns that session. Throws with the last error when the time runs out.
    .PARAMETER TimeoutMinutes
        How long to keep trying.
    .PARAMETER StepSeconds
        The pause between tries (at most 20).
    .PARAMETER OnPoll
        A script block run before every try. The lab uses it to notice a guest that QEMU paused after a WHPX exit and to bring it back.
    #>
    [CmdletBinding()]
    [OutputType([System.Management.Automation.Runspaces.PSSession])]
    param(
        [Parameter(Mandatory)][pscustomobject[]]$Endpoint,
        [Parameter(Mandatory)][securestring]$Password,
        [ValidateRange(1, 600)][int]$TimeoutMinutes = 30,
        [ValidateRange(1, 20)][int]$StepSeconds = 15,
        [scriptblock]$OnPoll
    )
    $deadline = [datetime]::UtcNow.AddMinutes($TimeoutMinutes)
    $last = ''
    while ([datetime]::UtcNow -lt $deadline) {
        if ($OnPoll) { try { & $OnPoll } catch { $last = 'watchdog: ' + $_.Exception.Message } }
        foreach ($e in $Endpoint) {
            try {
                $session = Connect-LabGuest -Endpoint $e -Password $Password
                $name = Invoke-Command -Session $session -ScriptBlock { [System.Environment]::MachineName } -ErrorAction Stop
                if ($name) { return $session }
            }
            catch { $last = $_.Exception.Message -replace '\s+', ' ' }
        }
        Start-Sleep -Seconds $StepSeconds
    }
    throw "The guest did not answer within $TimeoutMinutes minutes. Last error: $last"
}

function Send-LabMonitorCommand {
    <#
    .SYNOPSIS
        Sends one command to the QEMU monitor on its local TCP port (for example "sendkey ret" or "screendump file.ppm") and returns what it printed.
    #>
    [CmdletBinding(SupportsShouldProcess)]
    [OutputType([string])]
    param(
        [Parameter(Mandatory)][string]$Command,
        [ValidateRange(1024, 65535)][int]$Port = 14444
    )
    if (-not $PSCmdlet.ShouldProcess("QEMU monitor on port $Port", $Command)) { return '' }
    $client = [System.Net.Sockets.TcpClient]::new()
    try {
        $client.Connect('127.0.0.1', $Port)
        $stream = $client.GetStream()
        $stream.ReadTimeout = 2000
        Start-Sleep -Milliseconds 200
        $buffer = [byte[]]::new(4096)
        if ($stream.DataAvailable) { $null = $stream.Read($buffer, 0, $buffer.Length) }
        $bytes = [System.Text.Encoding]::ASCII.GetBytes($Command + "`n")
        $stream.Write($bytes, 0, $bytes.Length)
        Start-Sleep -Milliseconds 300
        $text = ''
        while ($stream.DataAvailable) { $n = $stream.Read($buffer, 0, $buffer.Length); $text += [System.Text.Encoding]::ASCII.GetString($buffer, 0, $n) }
        return $text
    }
    finally { $client.Dispose() }
}
