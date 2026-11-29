function Get-ConnectWiseConfiguration {
    <#
    .SYNOPSIS
        Reads one ConnectWise Manage company configuration (a device record) by id, or every configuration, following forward-only paging.
    .DESCRIPTION
        GET /company/configurations/{id} or GET /company/configurations. The list is read the way Get-ConnectWiseTicket reads tickets: the header pagination-type: forward-only, pageSize 1000, the Link
        header's rel="next" followed as given but only on the API's own host and path, a configuration id seen twice and more than 500 pages refused. No conditions are sent: the grammar is on no saved page.
    .PARAMETER Session
        A session from Connect-ConnectWise.
    .PARAMETER Id
        One configuration id. A 404 returns nothing.
    .EXAMPLE
        Get-ConnectWiseConfiguration -Session $cw | Where-Object { $_.company.id -eq 5 }
    .OUTPUTS
        The configuration objects as ConnectWise returned them.
    #>
    [CmdletBinding(DefaultParameterSetName = 'List')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory, ParameterSetName = 'ById')][ValidateRange(1, [int]::MaxValue)][int]$Id
    )
    if ($PSCmdlet.ParameterSetName -eq 'ById') {
        $response = Invoke-ConnectWiseRequest -Session $Session -Method GET -Route "/company/configurations/$Id"
        if ($response.StatusCode -eq 404) { return }
        if ($response.StatusCode -ne 200) { throw "ConnectWise answered $($response.StatusCode) for configuration $Id." }
        ConvertFrom-MspJson -Content $response.Content -What 'ConnectWise'
        return
    }
    $maxPages = 500
    $seenIds = [System.Collections.Generic.HashSet[int]]::new()
    $url = $null
    for ($page = 1; $page -le $maxPages; $page++) {
        $response = if ($url) { Invoke-ConnectWiseRequest -Session $Session -Method GET -Url $url -ForwardOnly }
        else { Invoke-ConnectWiseRequest -Session $Session -Method GET -Route '/company/configurations' -Query @{ pageSize = 1000 } -ForwardOnly }
        if ($response.StatusCode -ne 200) { throw "ConnectWise answered $($response.StatusCode) for the configuration list." }
        $rows = ConvertFrom-MspJson -Content $response.Content -What 'ConnectWise'
        if ($rows -isnot [array]) { throw 'ConnectWise answered the configuration list with something that is not a list.' }
        foreach ($row in $rows) {
            $rowId = Get-MspProperty -InputObject $row -Name 'id' -Default $null
            if ($rowId -isnot [int] -and $rowId -isnot [long]) { throw 'ConnectWise returned a configuration with no integer id.' }
            if (-not $seenIds.Add([int]$rowId)) { throw "ConnectWise returned configuration $rowId twice." }
            $row
        }
        $url = Get-ConnectWiseNextUrl -Session $Session -Link (Get-MspHeaderValue -Headers $response.Headers -Name 'Link')
        if (-not $url) { return }
    }
    throw "ConnectWise still had a next page after $maxPages pages; stopped."
}
