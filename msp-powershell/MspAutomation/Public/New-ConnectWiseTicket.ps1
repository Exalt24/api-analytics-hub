function New-ConnectWiseTicket {
    <#
    .SYNOPSIS
        Creates a ConnectWise Manage service ticket (POST /service/tickets) with a priority and a first note.
    .DESCRIPTION
        The OpenAPI file requires summary (at most 100 characters) and company. initialDescription is the fields the file marks "Only available for POST"; it becomes the first note.
        Supports -WhatIf and -Confirm. With -WhatIf nothing is sent and nothing is returned.
    .PARAMETER Session
        A session from Connect-ConnectWise.
    .PARAMETER Summary
        The ticket summary, 1 to 100 characters.
    .PARAMETER CompanyId
        The ConnectWise company the ticket is for.
    .PARAMETER PriorityId
        The id of one of this tenant's priorities. Ids are the tenant's own; the module's rules file carries a table of them.
    .PARAMETER BoardId
        Optional board id.
    .PARAMETER InitialDescription
        The first note's text.
    .EXAMPLE
        New-ConnectWiseTicket -Session $cw -Summary 'Disk space low on SRV-042' -CompanyId 5 -PriorityId 2 -InitialDescription 'Raised by NinjaOne.' -WhatIf
    .OUTPUTS
        The created ticket as ConnectWise returned it.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidateLength(1, 100)][string]$Summary,
        [Parameter(Mandatory)][ValidateRange(1, [int]::MaxValue)][int]$CompanyId,
        [ValidateRange(1, [int]::MaxValue)][int]$PriorityId,
        [ValidateRange(1, [int]::MaxValue)][int]$BoardId,
        [string]$InitialDescription
    )
    if ([string]::IsNullOrWhiteSpace($Summary)) { throw [System.ArgumentException]::new('Summary must not be blank.') }
    $body = [ordered]@{ summary = $Summary.Trim(); company = @{ id = $CompanyId } }
    if ($PSBoundParameters.ContainsKey('PriorityId')) { $body.priority = @{ id = $PriorityId } }
    if ($PSBoundParameters.ContainsKey('BoardId')) { $body.board = @{ id = $BoardId } }
    if ($InitialDescription) { $body.initialDescription = $InitialDescription }
    if (-not $PSCmdlet.ShouldProcess("ConnectWise company $CompanyId", "create ticket '$($Summary.Trim())'")) { return }
    $response = Invoke-ConnectWiseRequest -Session $Session -Method POST -Route '/service/tickets' -Body $body
    if ($response.StatusCode -ne 201) { throw "ConnectWise answered $($response.StatusCode) when the ticket was created." }
    ConvertFrom-MspJson -Content $response.Content -What 'ConnectWise'
}
