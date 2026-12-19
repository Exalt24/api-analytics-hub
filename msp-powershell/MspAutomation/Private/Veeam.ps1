function Invoke-MspVeeamRequest {
    <#
    .SYNOPSIS
        One GET to the Veeam Backup & Replication REST API with the bearer token and the x-api-version header the reference requires. Never sends anything else than a GET.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidatePattern('^/api/v1/[A-Za-z/]+$')][string]$Path,
        [string]$QueryString = '',
        [string]$ApiVersion = '1.3-rev3'
    )
    $uri = $Session.BaseUrl.TrimEnd('/') + $Path + $(if ($QueryString) { "?$QueryString" } else { '' })
    $headers = @{ 'x-api-version' = $ApiVersion; Accept = 'application/json' }
    $splat = @{ Uri = $uri; Method = 'GET'; Headers = $headers; Authentication = 'Bearer'; Token = $Session.Token; SkipHttpErrorCheck = $true; TimeoutSec = 60 }
    if ($Session.PSObject.Properties['SkipCertificateCheck'] -and $Session.SkipCertificateCheck) { $splat.SkipCertificateCheck = $true }
    $response = Invoke-WebRequest @splat
    [pscustomobject]@{ StatusCode = [int]$response.StatusCode; Content = [string]$response.Content }
}

function Get-MspVeeamCollection {
    <#
    .SYNOPSIS
        Every item of a Veeam list endpoint: pages with skip and limit (200 a page) until the pagination block says the total was read. A non-200 answer throws a message with the status and the path only.
    #>
    [CmdletBinding()]
    [OutputType([object])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][string]$Path,
        [string]$Filter = ''
    )
    $items = [System.Collections.Generic.List[object]]::new()
    $skip = 0
    for ($page = 1; $page -le 500; $page++) {
        $query = "skip=$skip&limit=200" + $(if ($Filter) { "&$Filter" } else { '' })
        $response = Invoke-MspVeeamRequest -Session $Session -Path $Path -QueryString $query
        if ($response.StatusCode -ne 200) { throw "Veeam answered $($response.StatusCode) for $Path." }
        $body = ConvertFrom-MspJson -Content $response.Content -What 'Veeam'
        $dataProperty = $body.PSObject.Properties['data']   # read as a property: a function return would unroll the array
        if ($null -eq $dataProperty -or $dataProperty.Value -isnot [array]) { throw 'Veeam answered a list with something that is not an array.' }
        $data = $dataProperty.Value
        foreach ($item in $data) { $items.Add($item) }
        $total = [int](Get-MspProperty -InputObject (Get-MspProperty -InputObject $body -Name 'pagination' -Default $null) -Name 'total' -Default 0)
        $skip += $data.Count
        if ($data.Count -eq 0 -or $skip -ge $total) { break }
    }
    $items.ToArray()
}
