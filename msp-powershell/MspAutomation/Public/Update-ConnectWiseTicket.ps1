function Update-ConnectWiseTicket {
    <#
    .SYNOPSIS
        Changes a ticket's priority and/or board with a PATCH (a list of op, path, value objects), the call the OpenAPI file describes as "Patch Ticket".
    .DESCRIPTION
        Only replace operations on /priority and /board, each with an object value naming an id. The file types a patch value as object and gives no path grammar, so these two paths are the
        module's own choice (docs/MSP_SOURCES.md). Supports -WhatIf and -Confirm. With nothing to change it throws rather than send an empty patch.
    .PARAMETER Session
        A session from Connect-ConnectWise.
    .PARAMETER Id
        The ticket id.
    .PARAMETER PriorityId
        The new priority id.
    .PARAMETER BoardId
        The new board id.
    .EXAMPLE
        Update-ConnectWiseTicket -Session $cw -Id 1042 -PriorityId 1 -WhatIf
    .OUTPUTS
        The ticket after the patch, as ConnectWise returned it.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidateRange(1, [int]::MaxValue)][int]$Id,
        [ValidateRange(1, [int]::MaxValue)][int]$PriorityId,
        [ValidateRange(1, [int]::MaxValue)][int]$BoardId
    )
    $operations = [System.Collections.Generic.List[object]]::new()
    if ($PSBoundParameters.ContainsKey('PriorityId')) { $operations.Add([ordered]@{ op = 'replace'; path = '/priority'; value = @{ id = $PriorityId } }) }
    if ($PSBoundParameters.ContainsKey('BoardId')) { $operations.Add([ordered]@{ op = 'replace'; path = '/board'; value = @{ id = $BoardId } }) }
    if ($operations.Count -eq 0) { throw [System.ArgumentException]::new('Give a PriorityId or a BoardId: there is nothing to change.') }
    if (-not $PSCmdlet.ShouldProcess("ConnectWise ticket $Id", 'patch ' + (($operations | ForEach-Object { $_.path }) -join ', '))) { return }
    $response = Invoke-ConnectWiseRequest -Session $Session -Method PATCH -Route "/service/tickets/$Id" -Body @($operations)
    if ($response.StatusCode -ne 200) { throw "ConnectWise answered $($response.StatusCode) when ticket $Id was patched." }
    ConvertFrom-MspJson -Content $response.Content -What 'ConnectWise'
}
