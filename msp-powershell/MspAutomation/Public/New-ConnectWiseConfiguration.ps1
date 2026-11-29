function New-ConnectWiseConfiguration {
    <#
    .SYNOPSIS
        Creates a ConnectWise Manage company configuration (POST /company/configurations): the PSA's record of a device.
    .DESCRIPTION
        The OpenAPI file requires name (at most 100 characters), type and company, and caps deviceIdentifier at 100 and osType at 250 characters; the lengths are checked here before anything is sent. Type
        and company are sent as objects naming an id. Supports -WhatIf and -Confirm. With -WhatIf nothing is sent and nothing is returned. The undo is Update-ConnectWiseConfiguration -Active $false
        (Undo-MspInventoryFix does it): the module never deletes a configuration.
    .PARAMETER Session
        A session from Connect-ConnectWise.
    .PARAMETER Name
        The configuration name, 1 to 100 characters.
    .PARAMETER CompanyId
        The ConnectWise company the device belongs to.
    .PARAMETER TypeId
        The id of one of this tenant's configuration types (the ids are the tenant's own).
    .PARAMETER DeviceIdentifier
        The device identifier, up to 100 characters. This module keeps the NinjaOne device uid here.
    .PARAMETER OsType
        The operating system type text, up to 250 characters.
    .PARAMETER Active
        Whether the configuration is active.
    .EXAMPLE
        New-ConnectWiseConfiguration -Session $cw -Name 'SRV-042' -CompanyId 5 -TypeId 1 -DeviceIdentifier '2f0c0f4e-0000-4000-8000-000000000001' -OsType 'Windows Server' -WhatIf
    .OUTPUTS
        The created configuration as ConnectWise returned it.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidateLength(1, 100)][string]$Name,
        [Parameter(Mandatory)][ValidateRange(1, [int]::MaxValue)][int]$CompanyId,
        [Parameter(Mandatory)][ValidateRange(1, [int]::MaxValue)][int]$TypeId,
        [ValidateLength(0, 100)][string]$DeviceIdentifier,
        [ValidateLength(0, 250)][string]$OsType,
        [bool]$Active
    )
    if ([string]::IsNullOrWhiteSpace($Name)) { throw [System.ArgumentException]::new('Name must not be blank.') }
    $body = [ordered]@{ name = $Name.Trim(); type = @{ id = $TypeId }; company = @{ id = $CompanyId } }
    if ($PSBoundParameters.ContainsKey('DeviceIdentifier')) { $body.deviceIdentifier = $DeviceIdentifier }
    if ($PSBoundParameters.ContainsKey('OsType')) { $body.osType = $OsType }
    if ($PSBoundParameters.ContainsKey('Active')) { $body.activeFlag = $Active }
    if (-not $PSCmdlet.ShouldProcess("ConnectWise company $CompanyId", "create configuration '$($Name.Trim())'")) { return }
    $response = Invoke-ConnectWiseRequest -Session $Session -Method POST -Route '/company/configurations' -Body $body
    if ($response.StatusCode -ne 201) { throw "ConnectWise answered $($response.StatusCode) when the configuration was created." }
    ConvertFrom-MspJson -Content $response.Content -What 'ConnectWise'
}
