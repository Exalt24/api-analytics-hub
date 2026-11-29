function Get-NinjaDevice {
    <#
    .SYNOPSIS
        Lists the devices of a NinjaOne tenant (GET /v2/devices), or reads one device with its details (GET /v2/device/{id}).
    .DESCRIPTION
        The device list pages with `after`, the last node id of the page before, as the OpenAPI file says; it gives no default or maximum page size and no way to tell a short last page from a cut one, so
        this reads until a page is empty and refuses a page whose ids do not rise (a repeated first page, a device listed twice). With -DeviceId it returns the one device, or $null when NinjaOne says 404.
    .PARAMETER Session
        A session from Connect-NinjaOne.
    .PARAMETER DeviceId
        Read this one device by id instead of listing every device.
    .PARAMETER PageSize
        How many devices to ask for per page (1 to 1000). The module's own choice: the file names no limit.
    .EXAMPLE
        Get-NinjaDevice -Session $ninja | Where-Object offline | Select-Object id, displayName
    .OUTPUTS
        The device objects as NinjaOne returned them.
    #>
    [CmdletBinding(DefaultParameterSetName = 'List')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory, ParameterSetName = 'One')][ValidateRange(1, [int]::MaxValue)][int]$DeviceId,
        [Parameter(ParameterSetName = 'List')][ValidateRange(1, 1000)][int]$PageSize = 200
    )
    if ($PSCmdlet.ParameterSetName -eq 'One') {
        Invoke-NinjaOneRequest -Session $Session -Path "/v2/device/$DeviceId" -AllowNotFound
        return
    }
    $after = 0
    $seen = [System.Collections.Generic.HashSet[int]]::new()
    for ($page = 1; $page -le 10000; $page++) {
        $rows = Invoke-NinjaOneRequest -Session $Session -Path '/v2/devices' -Query @{ pageSize = $PageSize; after = $after }
        if ($rows -isnot [array]) { throw 'NinjaOne answered the device list with something that is not a list.' }
        if ($rows.Count -eq 0) { return }
        foreach ($row in $rows) {
            $id = [int](Get-MspProperty -InputObject $row -Name 'id' -Default -1)
            if ($id -le $after -or -not $seen.Add($id)) { throw 'NinjaOne returned a device list whose ids do not rise, so it was not read further.' }
            $row
        }
        $after = [int]$rows[$rows.Count - 1].id
    }
    throw 'NinjaOne still had devices after 10000 pages; stopped.'
}
