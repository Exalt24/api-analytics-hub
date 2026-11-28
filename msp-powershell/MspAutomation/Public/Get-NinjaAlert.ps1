function Get-NinjaAlert {
    <#
    .SYNOPSIS
        Lists the ACTIVE alerts of a NinjaOne tenant, optionally narrowed by source type, device or alert uid.
    .DESCRIPTION
        Calls GET /v2/alerts. NinjaOne's OpenAPI file lists active alerts only and gives that list no paging, so an alert that was reset before the call is never returned: absence from this
        list is how the remediation runbook knows a fix worked. SourceType is sent as the file's sourceType filter and checked again here; DeviceId and Uid are compared here only.
    .PARAMETER Session
        A session from Connect-NinjaOne.
    .PARAMETER SourceType
        One of NinjaOne's alert source types, for example CONDITION_AGENT_DISK_FREE_SPACE. Sent to NinjaOne as the sourceType filter.
    .PARAMETER DeviceId
        Keep only alerts raised by this device id.
    .PARAMETER Uid
        Keep only the alert with this uid.
    .EXAMPLE
        Get-NinjaAlert -Session $session -SourceType CONDITION_AGENT_DISK_FREE_SPACE
    .OUTPUTS
        The alert objects as NinjaOne returned them.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [ValidatePattern('^[A-Z0-9_]+$')][string]$SourceType,
        [ValidateRange(1, [int]::MaxValue)][int]$DeviceId,
        [string]$Uid
    )
    $query = @{}
    if ($SourceType) { $query.sourceType = $SourceType }
    $body = Invoke-NinjaOneRequest -Session $Session -Path '/v2/alerts' -Query $query
    if ($body -isnot [array]) { throw 'NinjaOne answered the alert list with something that is not a list.' }
    foreach ($alert in $body) {
        if ($PSBoundParameters.ContainsKey('DeviceId') -and [int](Get-MspProperty -InputObject $alert -Name 'deviceId' -Default -1) -ne $DeviceId) { continue }
        if ($SourceType -and [string](Get-MspProperty -InputObject $alert -Name 'sourceType' -Default '') -ne $SourceType) { continue }
        if ($Uid -and [string](Get-MspProperty -InputObject $alert -Name 'uid' -Default '') -ne $Uid) { continue }
        $alert
    }
}
