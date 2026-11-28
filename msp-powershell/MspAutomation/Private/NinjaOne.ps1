function Sync-NinjaOneToken {
    <#
    .SYNOPSIS
        Asks for a new access token and stores it in the session. Used by Connect-NinjaOne and by the session itself.
    #>
    [Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSAvoidUsingConvertToSecureStringWithPlainText', '', Justification = 'The token arrives as plain text in the answer; it is wrapped at once so it is never printed.')]
    [CmdletBinding()]
    [OutputType([void])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session
    )
    $form = @{
        grant_type    = 'client_credentials'
        client_id     = $Session.Credential.UserName
        client_secret = $Session.Credential.GetNetworkCredential().Password
        scope         = $Session.Scope
    }
    $response = Invoke-MspHttp -Method POST -Uri ($Session.BaseUrl + '/ws/oauth/token') -Body $form -What 'NinjaOne sign in'
    if ($response.StatusCode -ne 200) {
        $word = 'no error word'
        try {
            $parsed = ConvertFrom-MspJson -Content $response.Content -What 'NinjaOne sign in'
            $candidate = [string](Get-MspProperty -InputObject $parsed -Name 'error' -Default '')
            if ($candidate -match '^[a-z_]{1,40}$') { $word = $candidate }
        }
        catch { Write-Verbose 'The refusal had no readable error word.' }
        throw "NinjaOne refused the sign in with status $($response.StatusCode) ($word); check the app registration."
    }
    $token = ConvertFrom-MspJson -Content $response.Content -What 'NinjaOne sign in'
    $accessToken = [string](Get-MspProperty -InputObject $token -Name 'access_token' -Default '')
    $type = [string](Get-MspProperty -InputObject $token -Name 'token_type' -Default '')
    $seconds = Get-MspProperty -InputObject $token -Name 'expires_in' -Default 0
    $numeric = $seconds -is [int] -or $seconds -is [long] -or $seconds -is [double]
    if (-not $accessToken -or $type -ne 'Bearer' -or -not $numeric -or [double]$seconds -le 0) {
        throw 'NinjaOne answered the sign in without a usable Bearer token.'
    }
    $Session.Token = ConvertTo-SecureString -String $accessToken -AsPlainText -Force
    $Session.ExpiresAt = [datetimeoffset]::UtcNow.AddSeconds([math]::Max(0, [double]$seconds - 60))
}

function Invoke-NinjaOneRequest {
    <#
    .SYNOPSIS
        A GET against the NinjaOne API with the session's token: renewed when it is about to expire, and once more on a 401. Returns the parsed JSON.
    #>
    [CmdletBinding()]
    [OutputType([object])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidatePattern('^/v2/[A-Za-z/]+$')][string]$Path,
        [hashtable]$Query = @{}
    )
    if ([datetimeoffset]::UtcNow -ge $Session.ExpiresAt) { Sync-NinjaOneToken -Session $Session }
    $uri = $Session.BaseUrl + $Path
    if ($Query.Count -gt 0) {
        $pairs = foreach ($key in ($Query.Keys | Sort-Object)) { '{0}={1}' -f [uri]::EscapeDataString([string]$key), [uri]::EscapeDataString([string]$Query[$key]) }
        $uri += '?' + ($pairs -join '&')
    }
    for ($try = 1; $try -le 2; $try++) {
        $bearer = [System.Net.NetworkCredential]::new('', $Session.Token).Password
        $response = Invoke-MspHttp -Method GET -Uri $uri -Headers @{ Authorization = "Bearer $bearer"; Accept = 'application/json' } -What 'NinjaOne'
        if ($response.StatusCode -eq 401 -and $try -eq 1) {
            Sync-NinjaOneToken -Session $Session
            continue
        }
        if ($response.StatusCode -ne 200) { throw "NinjaOne answered $($response.StatusCode) for $Path." }
        return ConvertFrom-MspJson -Content $response.Content -What 'NinjaOne'
    }
}
