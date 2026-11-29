function Get-MspAlertMarker {
    <#
    .SYNOPSIS
        The text a ticket's summary starts with so a later run finds it: "[NJ " and the first 8 characters of the alert uid with the dashes removed, lower case, then "]".
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param(
        [Parameter(Mandatory)][AllowEmptyString()][string]$Uid
    )
    $flat = ($Uid -replace '-', '').ToLowerInvariant()
    if ($flat.Length -gt 8) { $flat = $flat.Substring(0, 8) }
    return "[NJ $flat]"
}

function Get-MspTicketNote {
    <#
    .SYNOPSIS
        The text of the first note of a new remediation ticket, or of the note added when an existing ticket's priority is raised.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Item,
        [Parameter(Mandatory)][string]$Marker,
        [Parameter(Mandatory)][pscustomobject]$Decision,
        [Parameter(Mandatory)][string]$Reason,
        [Parameter(Mandatory)][bool]$Failed,
        [Parameter(Mandatory)][int]$Checks,
        [AllowEmptyString()][string]$Detail,
        [Parameter(Mandatory)][string]$DeviceName
    )
    $sev = [string](Get-MspProperty -InputObject $Item -Name 'severity' -Default 'unknown')
    $head = "NinjaOne alert $Marker ($([string](Get-MspProperty -InputObject $Item -Name 'sourceType' -Default 'unknown source')), severity $sev) on $DeviceName."
    if ($Failed) {
        $said = if ($Detail.Length -gt 200) { $Detail.Substring(0, 200) } else { $Detail }
        return "$head Automatic action $($Decision.Action) (rule $($Decision.RuleId)) ran and the alert was still active after $Checks check(s). The executor said: $said"
    }
    return "$head No automatic action was taken: $Reason."
}

function Get-MspWindowsActionArgument {
    <#
    .SYNOPSIS
        The arguments the script block of one Windows action is called with: the service name for restart-service, nothing for the other actions.
    .DESCRIPTION
        Always an array of strings. The first version built this with an if expression that returned @($Service): PowerShell unrolls a one element array out of an if expression, so the caller
        held the string 'Spooler', and splatting a string splats its characters: the first run on a real Windows Server asked for a service called 'S'.
    #>
    [CmdletBinding()]
    [OutputType([object[]])]
    param(
        [Parameter(Mandatory)][string]$Action,
        [string]$Service
    )
    [string[]]$list = @()
    if ($Action -eq 'restart-service') { $list = @($Service) }
    return , $list
}
