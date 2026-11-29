function Get-MspDesiredFieldValue {
    <#
    .SYNOPSIS
        The value a ConnectWise field should hold for a NinjaOne device, from one field of the inventory mapping: the NinjaOne field's text, looked up in the mapping's value table when it has one (with the table's default
        for a value it does not list), trimmed and cut to the mapping's maxLength. The activeFlag field is a boolean, the others are text.
    #>
    [CmdletBinding()]
    [OutputType([bool], [string])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Field,
        [Parameter(Mandatory)][pscustomobject]$Device
    )
    $raw = [string](Get-MspProperty -InputObject $Device -Name $Field.ninja -Default '')
    $values = Get-MspProperty -InputObject $Field -Name 'values' -Default $null
    $value = $raw
    if ($null -ne $values) {
        $hit = if ($raw) { $values.PSObject.Properties[$raw] } else { $null }
        $value = if ($null -ne $hit) { $hit.Value } else { Get-MspProperty -InputObject $Field -Name 'default' -Default '' }
    }
    if ($Field.cw -eq 'activeFlag') { return [bool]$value }
    $text = ([string]$value).Trim()
    $max = Get-MspProperty -InputObject $Field -Name 'maxLength' -Default $null
    if ($null -ne $max -and $text.Length -gt [int]$max) { $text = $text.Substring(0, [int]$max) }
    return $text
}

function Test-MspSameFieldValue {
    <#
    .SYNOPSIS
        True when a configuration's actual value equals the desired one: booleans by value, text compared exactly (case counts) with a missing value read as empty.
    #>
    [CmdletBinding()]
    [OutputType([bool])]
    param(
        [AllowNull()][object]$Desired,
        [AllowNull()][object]$Actual
    )
    if ($Desired -is [bool]) { return ($Actual -is [bool] -and $Actual -eq $Desired) }
    return ([string]$Desired -ceq [string]$Actual)
}

function Get-MspConfigurationDifference {
    <#
    .SYNOPSIS
        The mapped fields on which a ConnectWise configuration differs from what a NinjaOne device implies, plus a company difference when the configuration belongs to another company than the mapping says.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Mapping,
        [Parameter(Mandatory)][pscustomobject]$Device,
        [Parameter(Mandatory)][pscustomobject]$Configuration,
        [Parameter(Mandatory)][int]$CompanyId
    )
    foreach ($field in @($Mapping.fields)) {
        $desired = Get-MspDesiredFieldValue -Field $field -Device $Device
        $actual = Get-MspProperty -InputObject $Configuration -Name $field.cw -Default $null
        if (-not (Test-MspSameFieldValue -Desired $desired -Actual $actual)) { [pscustomobject]@{ Field = $field.cw; Ninja = $desired; ConnectWise = $actual; Fixable = $true } }
    }
    $company = Get-MspProperty -InputObject $Configuration -Name 'company' -Default $null
    $actualCompanyId = Get-MspProperty -InputObject $company -Name 'id' -Default $null
    if ($actualCompanyId -ne $CompanyId) { [pscustomobject]@{ Field = 'company'; Ninja = $CompanyId; ConnectWise = $actualCompanyId; Fixable = $false } }
}

function Get-MspInventoryRow {
    <#
    .SYNOPSIS
        One row of the inventory comparison, with every field present and nothing yet decided about a fix.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][string]$Client,
        [string]$Org = '',
        [Parameter(Mandatory)][string]$Kind,
        [string]$Reason = '',
        [AllowNull()][object]$Device = $null,
        [AllowNull()][object]$Config = $null
    )
    [pscustomobject]@{
        PSTypeName = 'MspAutomation.InventoryRow'; Client = $Client; OrganizationId = $Org; Kind = $Kind; Reason = $Reason
        DeviceId = $(if ($Device) { [int]$Device.id } else { $null }); DeviceName = $(if ($Device) { [string](Get-MspProperty -InputObject $Device -Name 'displayName' -Default '') } else { $null })
        DeviceUid = $(if ($Device) { [string](Get-MspProperty -InputObject $Device -Name 'uid' -Default '') } else { $null }); ConfigurationId = $(if ($Config) { [int]$Config.id } else { $null })
        Fields = @(); SoftwareMissing = @(); SoftwareForbidden = @(); FixAction = 'None'; FixVerified = $null; Before = @{}; Detail = ''
    }
}
