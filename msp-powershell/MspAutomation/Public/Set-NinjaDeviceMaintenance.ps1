function Set-NinjaDeviceMaintenance {
    <#
    .SYNOPSIS
        Schedules a maintenance window for a device (PUT /v2/device/{id}/maintenance), the way NinjaOne's file describes it: the features to disable, an optional start, an end and a reason.
    .DESCRIPTION
        Needs a session whose scope holds management: the module refuses before sending anything otherwise. The end must be after the start (or after now when there is no start). The OpenAPI file lists
        the body fields and gives no value for a feature name, so the features are whatever the caller passes. Supports -WhatIf and -Confirm. The undo is Clear-NinjaDeviceMaintenance.
    .PARAMETER Session
        A session from Connect-NinjaOne with the management scope.
    .PARAMETER DeviceId
        The device id.
    .PARAMETER End
        When the maintenance window ends.
    .PARAMETER Start
        When it starts. NinjaOne defaults to now.
    .PARAMETER DisabledFeature
        The features to disable while it lasts (for example ALERTS).
    .PARAMETER Reason
        The reason message, up to 200 characters.
    .EXAMPLE
        Set-NinjaDeviceMaintenance -Session $ninja -DeviceId 12 -End (Get-Date).AddHours(2) -DisabledFeature ALERTS -Reason 'patching' -WhatIf
    .OUTPUTS
        $true when NinjaOne accepted the window; nothing under -WhatIf.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([bool])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidateRange(1, [int]::MaxValue)][int]$DeviceId,
        [Parameter(Mandatory)][datetimeoffset]$End,
        [datetimeoffset]$Start,
        [string[]]$DisabledFeature = @(),
        [ValidateLength(0, 200)][string]$Reason = ''
    )
    if (@($Session.Scope -split ' ') -notcontains 'management') { throw [System.InvalidOperationException]::new('Maintenance windows need a session signed in with the management scope.') }
    $from = if ($PSBoundParameters.ContainsKey('Start')) { $Start } else { Get-MspNow }
    if ($End -le $from) { throw [System.ArgumentException]::new('End must be after the start of the window.') }
    $body = [ordered]@{ disabledFeatures = @($DisabledFeature); end = $End.ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss'Z'") }
    if ($PSBoundParameters.ContainsKey('Start')) { $body.start = $Start.ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss'Z'") }
    if ($Reason) { $body.reasonMessage = $Reason }
    if (-not $PSCmdlet.ShouldProcess("device $DeviceId", "schedule maintenance until $($body.end)")) { return }
    $null = Invoke-NinjaOneRequest -Session $Session -Path "/v2/device/$DeviceId/maintenance" -Method PUT -Body $body -Expect @(200, 204)
    $true
}
