function Invoke-MspGraphRequest {
    <#
    .SYNOPSIS
        One Microsoft Graph call with the session's token and the shared retry rules (a 429 waits the server's Retry-After, a 5xx is tried again, a wait over the cap is thrown). Returns StatusCode, Headers and Content.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidateSet('GET', 'POST', 'PATCH', 'PUT', 'DELETE')][string]$Method,
        [string]$Path,
        [string]$Url,
        [hashtable]$Query = @{},
        [AllowNull()][object]$Body = $null
    )
    $uri = if ($Url) { $Url } else { $Session.BaseUrl + '/v1.0' + $Path }
    if ($Query.Count -gt 0) {
        # A system query option keeps its leading dollar sign unencoded, as the Graph pages write it.
        $pairs = foreach ($key in ($Query.Keys | Sort-Object)) {
            if ([string]$key -notmatch '^\$?[A-Za-z]+$') { throw [System.ArgumentException]::new('A query option name must be letters, with an optional leading dollar sign.') }
            '{0}={1}' -f $key, [uri]::EscapeDataString([string]$Query[$key])
        }
        $uri += '?' + ($pairs -join '&')
    }
    $bearer = [System.Net.NetworkCredential]::new('', $Session.Token).Password
    $params = @{ Method = $Method; Uri = $uri; Headers = @{ Authorization = "Bearer $bearer"; Accept = 'application/json' }; What = 'Microsoft Graph' }
    if ($null -ne $Body) {
        $params.Body = ConvertTo-Json -InputObject $Body -Depth 10 -Compress
        $params.ContentType = 'application/json'
    }
    return Invoke-MspHttp @params
}

function Get-MspGraphNextUrl {
    <#
    .SYNOPSIS
        The @odata.nextLink of a collection answer, or $null. It is returned only when it is on the session's own scheme and host and under /v1.0/, so the token is never sent elsewhere.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][pscustomobject]$Page
    )
    $link = Get-MspProperty -InputObject $Page -Name '@odata.nextLink' -Default $null
    if ($null -eq $link) { return $null }
    $next = $null
    if ($link -isnot [string] -or -not [uri]::TryCreate($link, [System.UriKind]::Absolute, [ref]$next)) { throw 'Graph named a next page that is not an address.' }
    $origin = [uri]$Session.BaseUrl
    if ($next.Scheme -ne $origin.Scheme -or $next.Authority -ne $origin.Authority -or $next.UserInfo -or $next.Fragment -or $next.AbsolutePath.Contains('..') -or -not $next.AbsolutePath.StartsWith('/v1.0/', [System.StringComparison]::Ordinal)) {
        throw 'Graph named a next page outside its own API, so it was not followed.'
    }
    return $next.AbsoluteUri
}

function Get-MspGraphCollection {
    <#
    .SYNOPSIS
        Every item of a Graph collection: follows @odata.nextLink as given until there is none, refuses a link it already followed, an item id it already saw and more than 1000 pages, and returns the items in order.
    .DESCRIPTION
        The paging page says a page may hold zero results and still carry a link, that the whole link is used as given, and that no other header than Authorization is carried over. A non-200 answer throws a message
        with the status and the path only.
    #>
    [CmdletBinding()]
    [OutputType([object])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][string]$Path,
        [hashtable]$Query = @{}
    )
    $items = [System.Collections.Generic.List[object]]::new()
    $seenIds = [System.Collections.Generic.HashSet[string]]::new()
    $seenUrls = [System.Collections.Generic.HashSet[string]]::new()
    $url = $null
    for ($page = 1; $page -le 1000; $page++) {
        $response = if ($url) { Invoke-MspGraphRequest -Session $Session -Method GET -Url $url } else { Invoke-MspGraphRequest -Session $Session -Method GET -Path $Path -Query $Query }
        if ($response.StatusCode -ne 200) { throw "Graph answered $($response.StatusCode) for $Path." }
        $body = ConvertFrom-MspJson -Content $response.Content -What 'Graph'
        $valueProperty = $body.PSObject.Properties['value']
        if ($null -eq $valueProperty -or $valueProperty.Value -isnot [array]) { throw 'Graph answered a collection with something that is not a list.' }
        foreach ($item in $valueProperty.Value) {
            $id = [string](Get-MspProperty -InputObject $item -Name 'id' -Default '')
            if ($id) {
                if (-not $seenIds.Add($id)) { throw "Graph returned item $id twice." }
            }
            $items.Add($item)
        }
        $url = Get-MspGraphNextUrl -Session $Session -Page $body
        if (-not $url) { return $items.ToArray() }
        if (-not $seenUrls.Add($url)) { throw 'Graph named a next page it had already given.' }
    }
    throw 'Graph still had a next page after 1000 pages; stopped.'
}

function Get-MspGraphUserState {
    <#
    .SYNOPSIS
        Reads everything the lifecycle report needs about one user, fresh: the account (with $select, because the pages say accountEnabled and assignedLicenses are not returned otherwise), the direct and
        inherited licences, the groups it is a direct member of, its manager, and (when asked) whether its mailbox settings can be read. Returns Found = $false for a user Graph says does not exist.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][string]$UserKey,
        [switch]$Mailbox
    )
    $key = [uri]::EscapeDataString($UserKey)
    $select = 'accountEnabled,usageLocation,assignedLicenses,licenseAssignmentStates,signInSessionsValidFromDateTime,displayName,userPrincipalName'
    $response = Invoke-MspGraphRequest -Session $Session -Method GET -Path "/users/$key" -Query @{ '$select' = $select }
    if ($response.StatusCode -eq 404) { return [pscustomobject]@{ PSTypeName = 'MspAutomation.GraphUserState'; Found = $false } }
    if ($response.StatusCode -ne 200) { throw "Graph answered $($response.StatusCode) when the user was read." }
    $user = ConvertFrom-MspJson -Content $response.Content -What 'Graph'
    $id = [string](Get-MspProperty -InputObject $user -Name 'id' -Default '')
    $assigned = @(Get-MspProperty -InputObject $user -Name 'assignedLicenses' -Default @() | ForEach-Object { [string](Get-MspProperty -InputObject $_ -Name 'skuId' -Default '') })
    $states = @(Get-MspProperty -InputObject $user -Name 'licenseAssignmentStates' -Default @())
    $direct = @($states | Where-Object { $null -eq (Get-MspProperty -InputObject $_ -Name 'assignedByGroup' -Default $null) } | ForEach-Object { [string]$_.skuId } | Select-Object -Unique)
    $inherited = @($states | Where-Object { $null -ne (Get-MspProperty -InputObject $_ -Name 'assignedByGroup' -Default $null) } | ForEach-Object { [pscustomobject]@{ SkuId = [string]$_.skuId; GroupId = [string]$_.assignedByGroup } })
    $disabledPlans = @{}
    foreach ($row in @(Get-MspProperty -InputObject $user -Name 'assignedLicenses' -Default @())) { $disabledPlans[[string]$row.skuId] = @(Get-MspProperty -InputObject $row -Name 'disabledPlans' -Default @()) }

    $groups = @(Get-MspGraphCollection -Session $Session -Path "/users/$key/memberOf/microsoft.graph.group" -Query @{ '$select' = 'id,displayName,groupTypes' } | ForEach-Object {
            [pscustomobject]@{ Id = [string]$_.id; Name = [string](Get-MspProperty -InputObject $_ -Name 'displayName' -Default ''); Dynamic = (@(Get-MspProperty -InputObject $_ -Name 'groupTypes' -Default @()) -contains 'DynamicMembership') }
        })

    $managerId = $null
    $m = Invoke-MspGraphRequest -Session $Session -Method GET -Path "/users/$key/manager"
    if ($m.StatusCode -eq 200) { $managerId = [string](Get-MspProperty -InputObject (ConvertFrom-MspJson -Content $m.Content -What 'Graph') -Name 'id' -Default '') }
    elseif ($m.StatusCode -ne 404) { throw "Graph answered $($m.StatusCode) when the manager was read." }

    $mailboxReadable = $null
    if ($Mailbox) {
        $box = Invoke-MspGraphRequest -Session $Session -Method GET -Path "/users/$key/mailboxSettings"
        $mailboxReadable = ($box.StatusCode -eq 200)
    }
    [pscustomobject]@{
        PSTypeName       = 'MspAutomation.GraphUserState'
        Found            = $true
        Id               = $id
        UserPrincipalName = [string](Get-MspProperty -InputObject $user -Name 'userPrincipalName' -Default '')
        Enabled          = Get-MspProperty -InputObject $user -Name 'accountEnabled' -Default $null
        UsageLocation    = [string](Get-MspProperty -InputObject $user -Name 'usageLocation' -Default '')
        Licenses         = $assigned
        DirectLicenses   = $direct
        InheritedLicenses = $inherited
        DisabledPlans    = $disabledPlans
        Groups           = $groups
        ManagerId        = $managerId
        SessionsValidFrom = [string](Get-MspProperty -InputObject $user -Name 'signInSessionsValidFromDateTime' -Default '')
        MailboxReadable  = $mailboxReadable
    }
}

function Get-MspStep {
    <#
    .SYNOPSIS
        One step of a lifecycle run: its name, its target, how it ended (Done, Skipped, Failed, WhatIf or NotRun) and a short detail.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][ValidateSet('Done', 'Skipped', 'Failed', 'WhatIf', 'NotRun')][string]$Status,
        [string]$Detail = ''
    )
    [pscustomobject]@{ PSTypeName = 'MspAutomation.LifecycleStep'; Name = $Name; Status = $Status; Detail = $Detail }
}

function Get-MspFact {
    <#
    .SYNOPSIS
        One fact of a completion report: what was expected, what a fresh read observed, and Verified, Mismatch or Unreadable. Only a Verified fact counts as done.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][string]$Name,
        [AllowNull()][object]$Expected,
        [AllowNull()][object]$Observed,
        [bool]$Readable = $true
    )
    $status = if (-not $Readable) { 'Unreadable' } elseif ([string]$Expected -ceq [string]$Observed) { 'Verified' } else { 'Mismatch' }
    [pscustomobject]@{ PSTypeName = 'MspAutomation.CompletionFact'; Name = $Name; Expected = $Expected; Observed = $Observed; Status = $status }
}

function Invoke-MspGraphStep {
    <#
    .SYNOPSIS
        Runs one write as a lifecycle step: a thrown error becomes a Failed step carrying only the safe message (the status and the path, never a body or a token).
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][scriptblock]$Action,
        [string]$Detail = ''
    )
    try {
        & $Action
        Get-MspStep -Name $Name -Status Done -Detail $Detail
    }
    catch {
        Get-MspStep -Name $Name -Status Failed -Detail (ConvertTo-MspSafeText -Text $_.Exception.Message)
    }
}

function Assert-MspGraphWrite {
    <#
    .SYNOPSIS
        Throws unless a Graph write answered one of the given success statuses. The message holds the status and the route only.
    #>
    [CmdletBinding()]
    [OutputType([void])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Response,
        [Parameter(Mandatory)][int[]]$Expect,
        [Parameter(Mandatory)][string]$What
    )
    if ($Response.StatusCode -notin $Expect) { throw "Graph answered $($Response.StatusCode) when $What." }
}
