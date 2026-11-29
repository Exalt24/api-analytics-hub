# Reading what the QEMU monitor says about the guest. ConvertTo-LabVmStatus is pure and tested in CI; Get-LabVmStatus asks a running QEMU.

function ConvertTo-LabVmStatus {
    <#
    .SYNOPSIS
        Reads the monitor's answer to "info status" as running, paused or unreachable.
    .DESCRIPTION
        The monitor echoes the command with cursor-control bytes around it, so everything that is not printable ASCII or a line break is dropped before the line "VM status: ..." is matched.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param([Parameter(Mandatory)][AllowEmptyString()][string]$Text)
    $clean = $Text -replace '[^\x20-\x7E\r\n]', ''
    if ($clean -match 'VM status: running') { return 'running' }
    if ($clean -match 'VM status: paused') { return 'paused' }
    return 'unreachable'
}

function Get-LabVmStatus {
    <#
    .SYNOPSIS
        'running' or 'paused' as the QEMU monitor reports it, or 'unreachable' when the monitor does not answer (QEMU is gone).
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param([ValidateRange(1024, 65535)][int]$Port = 14444)
    try { return (ConvertTo-LabVmStatus -Text (Send-LabMonitorCommand -Command 'info status' -Port $Port)) }
    catch { return 'unreachable' }
}
