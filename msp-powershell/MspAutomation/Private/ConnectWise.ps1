function ConvertTo-MspSecret {
    <#
    .SYNOPSIS
        Wraps a string that must not be printed (a token, a Basic string) in a SecureString.
    #>
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingConvertToSecureStringWithPlainText', '', Justification = 'The text is built from keys the caller already holds; wrapping it keeps it out of output.')]
    [CmdletBinding()]
    [OutputType([securestring])]
    param(
        [Parameter(Mandatory)][string]$Text
    )
    return ConvertTo-SecureString -String $Text -AsPlainText -Force
}

function Invoke-ConnectWiseRequest {
    <#
    .SYNOPSIS
        One ConnectWise call with the session's keys, the clientId header and the retry rules. Returns StatusCode, Headers and Content.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidateSet('GET', 'POST', 'PATCH')][string]$Method,
        [string]$Route,
        [string]$Url,
        [hashtable]$Query = @{},
        [AllowNull()][object]$Body = $null,
        [switch]$ForwardOnly
    )
    $uri = if ($Url) { $Url } else { $Session.ApiUrl + $Route }
    if ($Query.Count -gt 0) {
        $pairs = foreach ($key in ($Query.Keys | Sort-Object)) { '{0}={1}' -f [uri]::EscapeDataString([string]$key), [uri]::EscapeDataString([string]$Query[$key]) }
        $uri += '?' + ($pairs -join '&')
    }
    $basic = [System.Net.NetworkCredential]::new('', $Session.Basic).Password
    $headers = @{ Authorization = "Basic $basic"; clientId = $Session.ClientId; Accept = 'application/json' }
    if ($ForwardOnly) { $headers['pagination-type'] = 'forward-only' }
    $params = @{ Method = $Method; Uri = $uri; Headers = $headers; What = 'ConnectWise' }
    if ($null -ne $Body) {
        $params.Body = ConvertTo-Json -InputObject $Body -Depth 10 -Compress
        $params.ContentType = 'application/json'
    }
    return Invoke-MspHttp @params
}

function Get-ConnectWiseNextUrl {
    <#
    .SYNOPSIS
        The rel="next" address of a Link header, or $null. It is returned only when it is on the same scheme and host as the API and under the API path, so the keys are never sent elsewhere.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [AllowNull()][string]$Link
    )
    if (-not $Link) { return $null }
    $match = [regex]::Match($Link, '<([^>]+)>\s*;\s*rel="?next"?')
    if (-not $match.Success) { return $null }
    $next = $null
    if (-not [uri]::TryCreate($match.Groups[1].Value, [System.UriKind]::Absolute, [ref]$next)) { throw 'ConnectWise named a next page that is not an address.' }
    $api = [uri]$Session.ApiUrl
    if ($next.Scheme -ne $api.Scheme -or $next.Authority -ne $api.Authority -or $next.AbsolutePath.Contains('..') -or -not $next.AbsolutePath.StartsWith($api.AbsolutePath.TrimEnd('/') + '/', [System.StringComparison]::Ordinal)) {
        throw 'ConnectWise named a next page outside its own API, so it was not followed.'
    }
    return $next.AbsoluteUri
}
