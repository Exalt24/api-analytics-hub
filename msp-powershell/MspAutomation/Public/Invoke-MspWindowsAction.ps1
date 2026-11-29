function Invoke-MspWindowsAction {
    <#
    .SYNOPSIS
        The real executor for Invoke-MspAlertRemediation: runs one allowlisted action on a Windows machine. WINDOWS ONLY. The Linux CI runs only its refusals; its work has run for real in the Windows lab (docs/windows-lab.md).
    .DESCRIPTION
        The checks that need no Windows run first and are tested everywhere: the action must be one of the four below, and a restart-service action must name a service from the allowlist.
        Then the platform check ($IsWindows) throws on any other system. Then -WhatIf/-Confirm, then the work, remotely through Invoke-Command when a ComputerName is given:

          clear-temp-files  deletes files not written for 7 days in %windir%\Temp and the user's TEMP, and returns the bytes freed on the system drive
          restart-service   Restart-Service -Name <allowlisted service>
          reset-dns         Clear-DnsClientCache, then Register-DnsClient
          resync-time       w32tm /resync /force

        WHAT HAS RUN: the work below ran on one Windows Server 2022 Evaluation machine (a domain controller in a QEMU virtual machine, docs/windows-lab.md), under PowerShell 7, with a reading of the
        machine before and after: restart-service on a running and on a stopped service and through -ComputerName, clear-temp-files, and reset-dns. resync-time ran only on a machine with no reachable
        time source, where it correctly reports that it did not resync; its success branch has not run. No Windows machine under a NinjaOne agent was used, and the CI runner is Linux.
        'reboot' is deliberately not an action: the rules table marks it high risk and the runbook never runs it.
    .PARAMETER Action
        clear-temp-files, restart-service, reset-dns or resync-time.
    .PARAMETER Service
        The service to restart. Required for restart-service and checked against -ServiceAllowlist.
    .PARAMETER ServiceAllowlist
        The services that may be restarted. Defaults to the module's remediation rules file.
    .PARAMETER ComputerName
        A remote machine to run on through PowerShell remoting. Omit to run on this machine.
    .EXAMPLE
        Invoke-MspWindowsAction -Action restart-service -Service Spooler -ComputerName srv-042.corp.example -WhatIf
    .OUTPUTS
        An object with Succeeded and Detail.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'High')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][ValidateSet('clear-temp-files', 'restart-service', 'reset-dns', 'resync-time')][string]$Action,
        [string]$Service,
        [string[]]$ServiceAllowlist,
        [string]$ComputerName
    )
    if ($Action -eq 'restart-service') {
        if (-not $ServiceAllowlist) {
            $ServiceAllowlist = @((Get-MspRuleSet -Name remediation).rules | Where-Object { $_.action -eq 'restart-service' } | ForEach-Object { $_.serviceAllowlist })
        }
        $listed = $ServiceAllowlist | Where-Object { $_ -ieq $Service } | Select-Object -First 1
        if (-not $Service -or -not $listed) { throw [System.ArgumentException]::new("The service '$Service' is not on the allowlist.") }
        $Service = $listed
    }
    elseif ($Service) {
        throw [System.ArgumentException]::new("Action $Action takes no service.")
    }
    if (-not $IsWindows) { throw [System.PlatformNotSupportedException]::new('Invoke-MspWindowsAction runs on Windows only.') }
    $target = if ($ComputerName) { $ComputerName } else { 'this machine' }
    if (-not $PSCmdlet.ShouldProcess($target, $Action)) {
        return [pscustomobject]@{ Succeeded = $false; Detail = 'WhatIf: nothing was run.' }
    }
    $work = switch ($Action) {
        'clear-temp-files' {
            {
                $before = (Get-PSDrive -Name ($env:SystemDrive.TrimEnd(':'))).Free
                $cutoff = (Get-Date).AddDays(-7)
                foreach ($folder in @((Join-Path $env:windir 'Temp'), $env:TEMP)) {
                    Get-ChildItem -LiteralPath $folder -File -Recurse -Force -ErrorAction SilentlyContinue |
                        Where-Object { $_.LastWriteTime -lt $cutoff } |
                        Remove-Item -Force -ErrorAction SilentlyContinue
                }
                $after = (Get-PSDrive -Name ($env:SystemDrive.TrimEnd(':'))).Free
                [pscustomobject]@{ Succeeded = $true; Detail = "freed $([math]::Max(0, $after - $before)) bytes" }
            }
        }
        'restart-service' {
            {
                param($Name)
                Restart-Service -Name $Name -Force -ErrorAction Stop
                $state = (Get-Service -Name $Name).Status
                [pscustomobject]@{ Succeeded = ($state -eq 'Running'); Detail = "service $Name is $state" }
            }
        }
        'reset-dns' {
            {
                Clear-DnsClientCache
                Register-DnsClient
                [pscustomobject]@{ Succeeded = $true; Detail = 'DNS client cache cleared and registration refreshed' }
            }
        }
        'resync-time' {
            {
                $output = & w32tm.exe /resync /force 2>&1 | Out-String
                # w32tm exits 0 even when it printed "The computer did not resync because no time data was available" (seen on Windows Server 2022, docs/windows-lab.md), so the exit code alone says nothing.
                # It prints "The command completed successfully." when the resync happened; the match is on that English text.
                $resynced = ($LASTEXITCODE -eq 0) -and ($output -match 'completed successfully') -and ($output -notmatch 'did not resync')
                [pscustomobject]@{ Succeeded = $resynced; Detail = $output.Trim() }
            }
        }
    }
    [string[]]$arguments = Get-MspWindowsActionArgument -Action $Action -Service $Service
    if ($ComputerName) {
        $result = Invoke-Command -ComputerName $ComputerName -ScriptBlock $work -ArgumentList $arguments -ErrorAction Stop
    }
    else {
        $result = & $work @arguments
    }
    [pscustomobject]@{ Succeeded = [bool]$result.Succeeded; Detail = [string]$result.Detail }
}
