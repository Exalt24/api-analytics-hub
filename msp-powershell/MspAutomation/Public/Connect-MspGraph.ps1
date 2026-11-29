function Connect-MspGraph {
    <#
    .SYNOPSIS
        Builds a Microsoft Graph session from an access token the caller already holds. It never signs in to Microsoft and never asks for a credential.
    .DESCRIPTION
        The saved Microsoft pages say nothing about how to obtain a token, so the module takes one (a SecureString) from the caller, for example from an app registration the caller manages, and keeps it
        out of every message. The address must be https on graph.microsoft.com (or a host named with -AllowedHost, for a national cloud), or http to 127.0.0.1 for a stand-in server, so the token cannot
        be sent anywhere else. Nothing is sent when the session is built.
        The permissions each function needs, from the saved pages, are listed in docs/msp-runbooks.md.
    .PARAMETER BaseUrl
        The Graph host as a bare address. Defaults to https://graph.microsoft.com.
    .PARAMETER Token
        The access token as a SecureString.
    .PARAMETER AllowedHost
        Another Graph host to trust (the pages name the national clouds and no host).
    .EXAMPLE
        $graph = Connect-MspGraph -Token (Read-Host -AsSecureString 'Graph access token')
    .OUTPUTS
        A session object (type MspAutomation.GraphSession).
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [uri]$BaseUrl = 'https://graph.microsoft.com',
        [Parameter(Mandatory)][securestring]$Token,
        [string[]]$AllowedHost = @()
    )
    $base = Assert-MspBaseUrl -Url $BaseUrl -What 'The Graph address'
    $hostName = ([uri]$base).Host
    if ($hostName -notin @('graph.microsoft.com', '127.0.0.1', 'localhost') -and $hostName -notin $AllowedHost) {
        throw [System.ArgumentException]::new("The Graph host '$hostName' is not one this module was given; name it with -AllowedHost.")
    }
    if ($Token.Length -eq 0) { throw [System.ArgumentException]::new('The token is empty.') }
    [pscustomobject]@{ PSTypeName = 'MspAutomation.GraphSession'; BaseUrl = $base; Token = $Token }
}
