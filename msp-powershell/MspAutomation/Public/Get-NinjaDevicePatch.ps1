function Get-NinjaDevicePatch {
    <#
    .SYNOPSIS
        Reads the patches of one device: the pending, approved, rejected and failed list, or with -Installed the installation history, for OS patches or third party software patches.
    .DESCRIPTION
        Calls GET /v2/device/{id}/os-patches or /software-patches, or with -Installed /os-patch-installs or /software-patch-installs. -Status, -Type and -Severity (the impact, for software) are sent as the
        filters the OpenAPI file lists. The file does not list the values a status, type or severity takes (it names FAILED and INSTALLED for the history only), so this returns the text NinjaOne sends.
    .PARAMETER Session
        A session from Connect-NinjaOne.
    .PARAMETER DeviceId
        The device id.
    .PARAMETER Kind
        Os (the default) or Software.
    .PARAMETER Installed
        Read the installation history (successful and failed attempts) instead of the pending list.
    .PARAMETER Status
        Keep only patches with this status (sent as the status filter).
    .PARAMETER Type
        Keep only patches of this type (sent as the type filter).
    .PARAMETER Severity
        Keep only patches with this severity (OS patches) or impact (software patches).
    .EXAMPLE
        Get-NinjaDevicePatch -Session $ninja -DeviceId 12 -Status PENDING
    .OUTPUTS
        The patch objects as NinjaOne returned them.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidateRange(1, [int]::MaxValue)][int]$DeviceId,
        [ValidateSet('Os', 'Software')][string]$Kind = 'Os',
        [switch]$Installed,
        [ValidatePattern('^[A-Z0-9_]+$')][string]$Status,
        [ValidatePattern('^[A-Z0-9_]+$')][string]$Type,
        [ValidatePattern('^[A-Z0-9_]+$')][string]$Severity
    )
    $word = $Kind.ToLowerInvariant()
    $route = if ($Installed) { "$word-patch-installs" } else { "$word-patches" }
    $query = @{}
    if ($Status) { $query.status = $Status }
    if ($Type) { $query.type = $Type }
    if ($Severity) { $query[$(if ($Kind -eq 'Os') { 'severity' } else { 'impact' })] = $Severity }
    $rows = Invoke-NinjaOneRequest -Session $Session -Path "/v2/device/$DeviceId/$route" -Query $query
    if ($rows -isnot [array]) { throw 'NinjaOne answered the patch list with something that is not a list.' }
    $rows
}
