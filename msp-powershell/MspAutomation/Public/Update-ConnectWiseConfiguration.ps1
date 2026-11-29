function Update-ConnectWiseConfiguration {
    <#
    .SYNOPSIS
        Patches fields of a ConnectWise Manage company configuration (PATCH /company/configurations/{id}) with replace operations.
    .DESCRIPTION
        Each field given becomes one replace operation: /name, /osType, /deviceIdentifier and /activeFlag with a plain value, /status with an object naming an id. The lengths the OpenAPI file lists are checked
        here first. The JSON Patch path grammar is on no saved page, so the paths are the field names of the schema with a leading slash, which is this module's own reading. A patch applies all or nothing in
        the stand-in; whether real ConnectWise does is unstated. Supports -WhatIf and -Confirm.
    .PARAMETER Session
        A session from Connect-ConnectWise.
    .PARAMETER Id
        The configuration id.
    .PARAMETER Name
        New name, 1 to 100 characters.
    .PARAMETER OsType
        New operating system type text, up to 250 characters.
    .PARAMETER DeviceIdentifier
        New device identifier, up to 100 characters.
    .PARAMETER Active
        Set activeFlag.
    .PARAMETER StatusId
        The id of one of this tenant's configuration statuses.
    .EXAMPLE
        Update-ConnectWiseConfiguration -Session $cw -Id 2001 -OsType 'Windows Server 2022' -WhatIf
    .OUTPUTS
        The patched configuration as ConnectWise returned it.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidateRange(1, [int]::MaxValue)][int]$Id,
        [ValidateLength(1, 100)][string]$Name,
        [ValidateLength(0, 250)][string]$OsType,
        [ValidateLength(0, 100)][string]$DeviceIdentifier,
        [bool]$Active,
        [ValidateRange(1, [int]::MaxValue)][int]$StatusId
    )
    $operations = [System.Collections.Generic.List[object]]::new()
    if ($PSBoundParameters.ContainsKey('Name')) { $operations.Add([ordered]@{ op = 'replace'; path = '/name'; value = $Name.Trim() }) }
    if ($PSBoundParameters.ContainsKey('OsType')) { $operations.Add([ordered]@{ op = 'replace'; path = '/osType'; value = $OsType }) }
    if ($PSBoundParameters.ContainsKey('DeviceIdentifier')) { $operations.Add([ordered]@{ op = 'replace'; path = '/deviceIdentifier'; value = $DeviceIdentifier }) }
    if ($PSBoundParameters.ContainsKey('Active')) { $operations.Add([ordered]@{ op = 'replace'; path = '/activeFlag'; value = $Active }) }
    if ($PSBoundParameters.ContainsKey('StatusId')) { $operations.Add([ordered]@{ op = 'replace'; path = '/status'; value = @{ id = $StatusId } }) }
    if ($operations.Count -eq 0) { throw [System.ArgumentException]::new('Give a field to change: there is nothing to patch.') }
    if (-not $PSCmdlet.ShouldProcess("ConnectWise configuration $Id", 'patch ' + (($operations | ForEach-Object { $_.path }) -join ', '))) { return }
    $response = Invoke-ConnectWiseRequest -Session $Session -Method PATCH -Route "/company/configurations/$Id" -Body @($operations)
    if ($response.StatusCode -ne 200) { throw "ConnectWise answered $($response.StatusCode) when configuration $Id was patched." }
    ConvertFrom-MspJson -Content $response.Content -What 'ConnectWise'
}
