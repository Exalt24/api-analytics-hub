function Get-MspGraphUser {
    <#
    .SYNOPSIS
        Reads one user from Microsoft Graph by id or user principal name, or lists every user by following the paging links.
    .DESCRIPTION
        GET /users/{id | userPrincipalName} or GET /users. Graph returns only a default set of properties (businessPhones, displayName, givenName, id, jobTitle, mail, mobilePhone, officeLocation,
        preferredLanguage, surname, userPrincipalName); accountEnabled, assignedLicenses, usageLocation and the sign in time must be named with -Select, so this passes them on. A user that does not exist
        gives $null. The list follows @odata.nextLink as given, only on the session's own host and under /v1.0/, and refuses a loop, a repeated user and more than 1000 pages.
    .PARAMETER Session
        A session from Connect-MspGraph.
    .PARAMETER UserPrincipalName
        The user's id or user principal name.
    .PARAMETER Select
        Property names to return in addition to the default set.
    .PARAMETER All
        List every user instead of reading one.
    .EXAMPLE
        Get-MspGraphUser -Session $graph -UserPrincipalName 'ada@acme.example' -Select accountEnabled, usageLocation
    .OUTPUTS
        The user objects as Graph returned them.
    #>
    [CmdletBinding(DefaultParameterSetName = 'One')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory, ParameterSetName = 'One', Position = 0)][ValidatePattern('^[^/\\?#\s]+$')][string]$UserPrincipalName,
        [ValidatePattern('^[A-Za-z]+$')][string[]]$Select = @(),
        [Parameter(Mandatory, ParameterSetName = 'All')][switch]$All
    )
    $query = @{}
    if ($Select.Count -gt 0) { $query['$select'] = ($Select -join ',') }
    if ($All) {
        Get-MspGraphCollection -Session $Session -Path '/users' -Query $query
        return
    }
    $response = Invoke-MspGraphRequest -Session $Session -Method GET -Path ('/users/' + [uri]::EscapeDataString($UserPrincipalName)) -Query $query
    if ($response.StatusCode -eq 404) { return $null }
    if ($response.StatusCode -ne 200) { throw "Graph answered $($response.StatusCode) when the user was read." }
    ConvertFrom-MspJson -Content $response.Content -What 'Graph'
}
