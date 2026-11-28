function Get-ConnectWiseTicket {
    <#
    .SYNOPSIS
        Reads one ConnectWise Manage service ticket by id, or every ticket (optionally only the open ones), following forward-only paging.
    .DESCRIPTION
        The list is read with the header pagination-type: forward-only and pageSize 1000 (the blog post saved beside the OpenAPI file gives 1,000 as the maximum). The next page is the URL in
        the Link header's rel="next", followed exactly as given but only when it is on the API's own host and under its path; a ticket id that appears twice (what a cursor that loops back returns) and more than 500
        pages are refused, so a changed cursor cannot loop. No conditions are sent: the condition grammar is on no saved page, so -OpenOnly cuts the
        list here by closedFlag.
    .PARAMETER Session
        A session from Connect-ConnectWise.
    .PARAMETER Id
        One ticket id. A 404 returns nothing.
    .PARAMETER OpenOnly
        Keep only tickets whose closedFlag is false.
    .EXAMPLE
        Get-ConnectWiseTicket -Session $cw -OpenOnly | Where-Object { $_.summary -like '*disk*' }
    .OUTPUTS
        The ticket objects as ConnectWise returned them.
    #>
    [CmdletBinding(DefaultParameterSetName = 'List')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory, ParameterSetName = 'ById')][ValidateRange(1, [int]::MaxValue)][int]$Id,
        [Parameter(ParameterSetName = 'List')][switch]$OpenOnly
    )
    if ($PSCmdlet.ParameterSetName -eq 'ById') {
        $response = Invoke-ConnectWiseRequest -Session $Session -Method GET -Route "/service/tickets/$Id"
        if ($response.StatusCode -eq 404) { return }
        if ($response.StatusCode -ne 200) { throw "ConnectWise answered $($response.StatusCode) for ticket $Id." }
        ConvertFrom-MspJson -Content $response.Content -What 'ConnectWise'
        return
    }
    $maxPages = 500
    $seenIds = [System.Collections.Generic.HashSet[int]]::new()
    $url = $null
    for ($page = 1; $page -le $maxPages; $page++) {
        $response = if ($url) { Invoke-ConnectWiseRequest -Session $Session -Method GET -Url $url -ForwardOnly }
        else { Invoke-ConnectWiseRequest -Session $Session -Method GET -Route '/service/tickets' -Query @{ pageSize = 1000 } -ForwardOnly }
        if ($response.StatusCode -ne 200) { throw "ConnectWise answered $($response.StatusCode) for the ticket list." }
        $rows = ConvertFrom-MspJson -Content $response.Content -What 'ConnectWise'
        if ($rows -isnot [array]) { throw 'ConnectWise answered the ticket list with something that is not a list.' }
        foreach ($row in $rows) {
            $rowId = Get-MspProperty -InputObject $row -Name 'id' -Default $null
            if ($rowId -isnot [int] -and $rowId -isnot [long]) { throw 'ConnectWise returned a ticket with no integer id.' }
            if (-not $seenIds.Add([int]$rowId)) { throw "ConnectWise returned ticket $rowId twice." }
            if ($OpenOnly -and [bool](Get-MspProperty -InputObject $row -Name 'closedFlag' -Default $false)) { continue }
            $row
        }
        $url = Get-ConnectWiseNextUrl -Session $Session -Link (Get-MspHeaderValue -Headers $response.Headers -Name 'Link')
        if (-not $url) { return }
    }
    throw "ConnectWise still had a next page after $maxPages pages; stopped."
}
