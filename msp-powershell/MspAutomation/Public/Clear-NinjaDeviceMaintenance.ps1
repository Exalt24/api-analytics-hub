function Clear-NinjaDeviceMaintenance {
    <#
    .SYNOPSIS
        Cancels the pending or active maintenance of a device (DELETE /v2/device/{id}/maintenance) and reads the device back to prove it: the undo of Set-NinjaDeviceMaintenance.
    .DESCRIPTION
        Needs a session whose scope holds management. Returns $true only when the device read afterwards carries no maintenance object. Supports -WhatIf and -Confirm.
    .PARAMETER Session
        A session from Connect-NinjaOne with the management scope.
    .PARAMETER DeviceId
        The device id.
    .EXAMPLE
        Clear-NinjaDeviceMaintenance -Session $ninja -DeviceId 12
    .OUTPUTS
        $true when the read back shows no maintenance, $false when it still does; nothing under -WhatIf.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([bool])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidateRange(1, [int]::MaxValue)][int]$DeviceId
    )
    if (@($Session.Scope -split ' ') -notcontains 'management') { throw [System.InvalidOperationException]::new('Maintenance windows need a session signed in with the management scope.') }
    if (-not $PSCmdlet.ShouldProcess("device $DeviceId", 'cancel maintenance')) { return }
    $null = Invoke-NinjaOneRequest -Session $Session -Path "/v2/device/$DeviceId/maintenance" -Method DELETE -Expect @(200, 204)
    $device = Invoke-NinjaOneRequest -Session $Session -Path "/v2/device/$DeviceId" -AllowNotFound
    return ($null -ne $device -and $null -eq (Get-MspProperty -InputObject $device -Name 'maintenance' -Default $null))
}
