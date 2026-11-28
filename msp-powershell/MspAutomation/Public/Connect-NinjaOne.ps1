function Connect-NinjaOne {
    <#
    .SYNOPSIS
        Signs in to the NinjaOne public API as an app (OAuth 2.0 client credentials) and returns a session for Get-NinjaAlert.
    .DESCRIPTION
        Sends client_id, client_secret, grant_type=client_credentials and a scope to {BaseUrl}/ws/oauth/token as a form, the way NinjaOne's client credentials page describes.
        The default scope is monitoring, which NinjaOne describes as read-only access to monitoring data and organization structure, so this module cannot change a device.
        The token is kept as a SecureString and is never written to a message. The session renews itself a minute before the token expires and once on a 401.
    .PARAMETER BaseUrl
        The API host, for example https://app.ninjarmm.com (NinjaOne's documentation names that host and no other for tenants outside the US). Only https, or http to 127.0.0.1.
    .PARAMETER Credential
        The app's client id as the user name and its client secret as the password.
    .PARAMETER Scope
        Space separated scopes to ask for. Defaults to monitoring.
    .EXAMPLE
        $session = Connect-NinjaOne -BaseUrl https://app.ninjarmm.com -Credential (Get-Credential)
        Get-NinjaAlert -Session $session | Format-Table uid, severity, subject
    .OUTPUTS
        A session object (type MspAutomation.NinjaOneSession).
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][uri]$BaseUrl,
        [Parameter(Mandatory)][pscredential]$Credential,
        [ValidatePattern('^[A-Za-z_]+( [A-Za-z_]+)*$')][string]$Scope = 'monitoring'
    )
    $base = Assert-MspBaseUrl -Url $BaseUrl -What 'The NinjaOne address'
    $session = [pscustomobject]@{
        PSTypeName = 'MspAutomation.NinjaOneSession'
        BaseUrl    = $base
        Credential = $Credential
        Scope      = $Scope
        Token      = $null
        ExpiresAt  = [datetimeoffset]::MinValue
    }
    Sync-NinjaOneToken -Session $session
    return $session
}
