function Add-ConnectWiseTicketNote {
    <#
    .SYNOPSIS
        Adds a note to a ticket (POST /service/tickets/{id}/notes).
    .DESCRIPTION
        The ServiceNote fields used are text and, for -Internal, internalAnalysisFlag (so the client does not see it). Supports -WhatIf and -Confirm.
    .PARAMETER Session
        A session from Connect-ConnectWise.
    .PARAMETER TicketId
        The ticket id.
    .PARAMETER Text
        The note text; it must not be blank.
    .PARAMETER Internal
        Mark the note as internal analysis.
    .EXAMPLE
        Add-ConnectWiseTicketNote -Session $cw -TicketId 1042 -Text 'Restarted Spooler; alert still active.' -Internal
    .OUTPUTS
        The note as ConnectWise returned it.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Low')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidateRange(1, [int]::MaxValue)][int]$TicketId,
        [Parameter(Mandatory)][string]$Text,
        [switch]$Internal
    )
    if ([string]::IsNullOrWhiteSpace($Text)) { throw [System.ArgumentException]::new('Text must not be blank.') }
    $body = [ordered]@{ text = $Text; internalAnalysisFlag = [bool]$Internal; detailDescriptionFlag = -not $Internal }
    if (-not $PSCmdlet.ShouldProcess("ConnectWise ticket $TicketId", 'add a note')) { return }
    $response = Invoke-ConnectWiseRequest -Session $Session -Method POST -Route "/service/tickets/$TicketId/notes" -Body $body
    if ($response.StatusCode -ne 201) { throw "ConnectWise answered $($response.StatusCode) when the note was added to ticket $TicketId." }
    ConvertFrom-MspJson -Content $response.Content -What 'ConnectWise'
}
