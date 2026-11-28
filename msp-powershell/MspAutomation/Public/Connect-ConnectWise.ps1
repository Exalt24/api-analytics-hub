function Connect-ConnectWise {
    <#
    .SYNOPSIS
        Builds a ConnectWise Manage session from an API member's keys and the integration's clientId, and checks them with one cheap call.
    .DESCRIPTION
        Every request carries Authorization: Basic base64(company+publicKey:privateKey) and a clientId header. The Basic string is the shape a third party blog post shows, and the OpenAPI
        file marks clientId a required header; ConnectWise's own developer portal could not be read (see docs/MSP_SOURCES.md). The check is GET /system/info. A refused key is a
        401 there and the function throws, so a wrong key is found before any ticket is touched.
    .PARAMETER ApiUrl
        The address up to and including the API root, for example https://na.myconnectwise.net/v4_6_release/apis/3.0. Only https, or http to 127.0.0.1.
    .PARAMETER CompanyId
        The company id used at sign in (not a ticket company).
    .PARAMETER Credential
        The API member's public key as the user name and private key as the password.
    .PARAMETER ClientId
        The integration's clientId.
    .PARAMETER SkipVerify
        Do not make the /system/info call.
    .EXAMPLE
        $cw = Connect-ConnectWise -ApiUrl $url -CompanyId acme -Credential (Get-Credential) -ClientId $clientId
    .OUTPUTS
        A session object (type MspAutomation.ConnectWiseSession).
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][uri]$ApiUrl,
        [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9_.-]{1,60}$')][string]$CompanyId,
        [Parameter(Mandatory)][pscredential]$Credential,
        [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9-]{8,64}$')][string]$ClientId,
        [switch]$SkipVerify
    )
    $base = Assert-MspBaseUrl -Url $ApiUrl -What 'The ConnectWise API address' -AllowPath
    $raw = '{0}+{1}:{2}' -f $CompanyId, $Credential.UserName, $Credential.GetNetworkCredential().Password
    $session = [pscustomobject]@{
        PSTypeName = 'MspAutomation.ConnectWiseSession'
        ApiUrl     = $base
        ClientId   = $ClientId
        Basic      = ConvertTo-MspSecret -Text ([Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($raw)))
    }
    if (-not $SkipVerify) {
        $response = Invoke-ConnectWiseRequest -Session $session -Method GET -Route '/system/info'
        if ($response.StatusCode -ne 200) { throw "ConnectWise refused the keys or the clientId (status $($response.StatusCode))." }
    }
    return $session
}
