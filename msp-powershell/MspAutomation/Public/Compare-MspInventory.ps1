function Compare-MspInventory {
    <#
    .SYNOPSIS
        Reconciles NinjaOne devices with ConnectWise configurations per client: reports the devices with no configuration, the configurations with no device, the fields that differ and (optionally) the software drift,
        and with -Fix creates or updates the ConnectWise side and reads each change back.
    .DESCRIPTION
        Devices come from GET /v2/devices and configurations from GET /company/configurations. They are matched on one key: the configuration's deviceIdentifier holds the NinjaOne device uid. The field
        mapping, the value tables, the company mapping, the configuration types and the software baseline are in data/inventory_mapping.json. Rows, devices first (by id) then the others (by configuration id):
          Ok          the configuration holds every mapped value.
          Missing     no configuration carries the device's uid.
          Mismatch    one is found and Fields lists each mapped field that differs (a company difference is listed and is never fixed).
          Unmapped    the device's organization has no company in the mapping, so it cannot be compared.
          Extra       a configuration of a managed type in a mapped company that no device matches (unknown-device) or that holds no device identifier (no-device-identifier).
          Duplicate   a second configuration with a uid that another configuration already carries.
        -IncludeSoftware also reads each mapped device's software (GET /v2/device/{id}/software) and lists SoftwareMissing (the baseline's required products for its node class that are absent) and
        SoftwareForbidden (the forbidden ones that are present); it is reported, never fixed.
        -Fix writes under -WhatIf and -Confirm: Missing creates the configuration (POST /company/configurations), Mismatch patches the fixable differing fields (PATCH /company/configurations/{id}), and each is read
        back (GET /company/configurations/{id}): FixVerified is true only when the read back holds the mapped values. Extra, Duplicate and company differences are never changed, and nothing is ever deleted.
        The undo is Undo-MspInventoryFix. No ConnectWise page saved says how the PSA is linked to the RMM; the uid convention is this module's own.
    .PARAMETER NinjaSession
        A session from Connect-NinjaOne.
    .PARAMETER ConnectWiseSession
        A session from Connect-ConnectWise.
    .PARAMETER MappingPath
        A mapping file other than the module's own.
    .PARAMETER OrganizationId
        Only these NinjaOne organizations (clients). Extras are then judged for the companies of these organizations only.
    .PARAMETER IncludeSoftware
        Also compare each device's software with the baseline.
    .PARAMETER Fix
        Create and update the ConnectWise configurations that are Missing or Mismatch.
    .PARAMETER Summary
        Return one line per client with the counts, instead of the rows.
    .PARAMETER RunLog
        A run log file to append one record per fix attempt to.
    .EXAMPLE
        Compare-MspInventory -NinjaSession $ninja -ConnectWiseSession $cw -IncludeSoftware | Where-Object Kind -ne Ok
    .EXAMPLE
        Compare-MspInventory -NinjaSession $ninja -ConnectWiseSession $cw -Fix -WhatIf
    .OUTPUTS
        One row per device or configuration: Client, OrganizationId, Kind, Reason, DeviceId, DeviceName, DeviceUid, ConfigurationId, Fields, SoftwareMissing, SoftwareForbidden, FixAction, FixVerified, Before and Detail.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$NinjaSession,
        [Parameter(Mandatory)][pscustomobject]$ConnectWiseSession,
        [string]$MappingPath,
        [ValidateRange(1, [int]::MaxValue)][int[]]$OrganizationId,
        [switch]$IncludeSoftware,
        [switch]$Fix,
        [switch]$Summary,
        [string]$RunLog
    )
    $mapping = if ($MappingPath) { Get-MspDataFile -Name inventory -Path $MappingPath } else { Get-MspDataFile -Name inventory }
    $runId = [guid]::NewGuid().ToString('N').Substring(0, 12)
    $devices = @(Get-NinjaDevice -Session $NinjaSession | Where-Object { -not $PSBoundParameters.ContainsKey('OrganizationId') -or $OrganizationId -contains [int](Get-MspProperty -InputObject $_ -Name 'organizationId' -Default 0) } | Sort-Object { [int]$_.id })
    $configs = @(Get-ConnectWiseConfiguration -Session $ConnectWiseSession | Sort-Object { [int]$_.id })
    $deviceUids = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::Ordinal)
    foreach ($d in $devices) { $null = $deviceUids.Add([string](Get-MspProperty -InputObject $d -Name 'uid' -Default '')) }
    $companies = $mapping.companies
    $judgedCompanyIds = @($companies.PSObject.Properties | Where-Object { -not $PSBoundParameters.ContainsKey('OrganizationId') -or $OrganizationId -contains [int]$_.Name } | ForEach-Object { [int]$_.Value.id })
    $claimed = @{}
    $rows = [System.Collections.Generic.List[object]]::new()

    foreach ($device in $devices) {
        $org = [string](Get-MspProperty -InputObject $device -Name 'organizationId' -Default '')
        $uid = [string](Get-MspProperty -InputObject $device -Name 'uid' -Default '')
        $company = $companies.PSObject.Properties[$org]
        if ($null -eq $company -or -not $org) { $rows.Add((Get-MspInventoryRow -Client "org $org" -Org $org -Kind Unmapped -Reason 'no-company-mapping' -Device $device)); continue }
        $companyId = [int]$company.Value.id
        $matching = @($configs | Where-Object { $uid -and ([string](Get-MspProperty -InputObject $_ -Name 'deviceIdentifier' -Default '')) -ceq $uid })
        if ($matching.Count -eq 0) {
            $row = Get-MspInventoryRow -Client $company.Value.name -Org $org -Kind Missing -Reason 'no-configuration' -Device $device
            $row.Fields = @(@($mapping.fields) | ForEach-Object { [pscustomobject]@{ Field = $_.cw; Ninja = (Get-MspDesiredFieldValue -Field $_ -Device $device); ConnectWise = $null; Fixable = $true } })
        }
        else {
            $config = $matching[0]
            $claimed[[int]$config.id] = $true
            $diff = @(Get-MspConfigurationDifference -Mapping $mapping -Device $device -Configuration $config -CompanyId $companyId)
            $row = Get-MspInventoryRow -Client $company.Value.name -Org $org -Kind $(if ($diff.Count -gt 0) { 'Mismatch' } else { 'Ok' }) -Reason $(if ($diff.Count -gt 0) { 'fields-differ' } else { '' }) -Device $device -Config $config
            $row.Fields = $diff
            foreach ($later in @($matching | Select-Object -Skip 1)) {
                $claimed[[int]$later.id] = $true
                $rows.Add((Get-MspInventoryRow -Client $company.Value.name -Org $org -Kind Duplicate -Reason 'duplicate-identifier' -Config $later))
            }
        }
        if ($IncludeSoftware) {
            $software = Invoke-NinjaOneRequest -Session $NinjaSession -Path "/v2/device/$($device.id)/software"
            $installed = @($software | ForEach-Object { [string](Get-MspProperty -InputObject $_ -Name 'name' -Default '') })
            $class = [string](Get-MspProperty -InputObject $device -Name 'nodeClass' -Default '')
            $required = @(Get-MspProperty -InputObject $mapping.software.required -Name $class -Default @())
            $row.SoftwareMissing = @($required | Where-Object { $r = $_; @($installed | Where-Object { $_ -ieq $r }).Count -eq 0 })
            $row.SoftwareForbidden = @(@($mapping.software.forbidden) | Where-Object { $f = $_; @($installed | Where-Object { $_ -ieq $f }).Count -gt 0 })
        }
        $rows.Add($row)
    }
    # duplicates were added before their device row; keep the order devices first, then the others, by moving them to the end
    $deviceRows = @($rows | Where-Object { $_.Kind -ne 'Duplicate' })
    $others = [System.Collections.Generic.List[object]]::new()
    foreach ($r in @($rows | Where-Object { $_.Kind -eq 'Duplicate' })) { $others.Add($r) }
    foreach ($config in $configs) {
        if ($claimed.ContainsKey([int]$config.id)) { continue }
        $type = Get-MspProperty -InputObject $config -Name 'type' -Default $null
        $company = Get-MspProperty -InputObject $config -Name 'company' -Default $null
        $companyId = Get-MspProperty -InputObject $company -Name 'id' -Default $null
        if (@($mapping.managedConfigurationTypeIds) -notcontains (Get-MspProperty -InputObject $type -Name 'id' -Default $null)) { continue }
        if ($judgedCompanyIds -notcontains $companyId) { continue }
        $identifier = [string](Get-MspProperty -InputObject $config -Name 'deviceIdentifier' -Default '')
        $name = [string](Get-MspProperty -InputObject $company -Name 'name' -Default "company $companyId")
        $others.Add((Get-MspInventoryRow -Client $name -Kind Extra -Reason $(if ($identifier) { 'unknown-device' } else { 'no-device-identifier' }) -Config $config))
    }
    $ordered = @($deviceRows) + @($others | Sort-Object { [int]$_.ConfigurationId })

    if ($Fix) {
        foreach ($row in $ordered) {
            if ($row.Kind -notin 'Missing', 'Mismatch') { continue }
            $device = $devices | Where-Object { [int]$_.id -eq $row.DeviceId } | Select-Object -First 1
            $companyId = [int]$companies.($row.OrganizationId).id
            $fixable = @($row.Fields | Where-Object { $_.Fixable })
            if ($row.Kind -eq 'Mismatch' -and $fixable.Count -eq 0) { $row.FixAction = 'NotFixable'; $row.Detail = 'only the company differs'; continue }
            $class = [string](Get-MspProperty -InputObject $device -Name 'nodeClass' -Default '')
            $typeId = [int](Get-MspProperty -InputObject $mapping.configurationTypes -Name $class -Default $mapping.configurationTypes.default)
            if (-not $PSCmdlet.ShouldProcess("$($row.Client): $($row.DeviceName)", $(if ($row.Kind -eq 'Missing') { 'create the ConnectWise configuration' } else { "patch $((@($fixable | ForEach-Object { $_.Field })) -join ', ')" }))) { $row.FixAction = 'WhatIf'; continue }
            try {
                if ($row.Kind -eq 'Missing') {
                    $values = @{}
                    foreach ($f in $row.Fields) { $values[$f.Field] = $f.Ninja }
                    $args2 = @{ Session = $ConnectWiseSession; Name = [string]$values['name']; CompanyId = $companyId; TypeId = $typeId; DeviceIdentifier = $row.DeviceUid; Confirm = $false }
                    if ($values.ContainsKey('osType')) { $args2.OsType = [string]$values['osType'] }
                    if ($values.ContainsKey('activeFlag')) { $args2.Active = [bool]$values['activeFlag'] }
                    $created = New-ConnectWiseConfiguration @args2
                    $row.ConfigurationId = [int]$created.id
                    $row.FixAction = 'Created'
                }
                else {
                    $args2 = @{ Session = $ConnectWiseSession; Id = $row.ConfigurationId; Confirm = $false }
                    foreach ($f in $fixable) {
                        $row.Before[$f.Field] = $f.ConnectWise
                        switch ($f.Field) { 'name' { $args2.Name = [string]$f.Ninja } 'osType' { $args2.OsType = [string]$f.Ninja } 'activeFlag' { $args2.Active = [bool]$f.Ninja } }
                    }
                    $null = Update-ConnectWiseConfiguration @args2
                    $row.FixAction = 'Updated'
                }
                $back = Get-ConnectWiseConfiguration -Session $ConnectWiseSession -Id $row.ConfigurationId
                $row.FixVerified = ($null -ne $back -and @(Get-MspConfigurationDifference -Mapping $mapping -Device $device -Configuration $back -CompanyId $companyId | Where-Object { $_.Fixable }).Count -eq 0 -and
                    ([string](Get-MspProperty -InputObject $back -Name 'deviceIdentifier' -Default '')) -ceq $row.DeviceUid)
                Write-MspRunLog -Path $RunLog -RunId $runId -FunctionName 'Compare-MspInventory' -Kind inventory -Target "$($row.Client): $($row.DeviceName)" -Action 'inventory-fix' -Result $(if ($row.FixVerified) { 'success' } else { 'failure' }) -Reason $(if ($row.FixVerified) { $row.FixAction } else { 'not-verified' })
            }
            catch {
                $row.FixAction = 'Failed'
                $row.Detail = ConvertTo-MspSafeText -Text $_.Exception.Message
                Write-MspRunLog -Path $RunLog -RunId $runId -FunctionName 'Compare-MspInventory' -Kind inventory -Target "$($row.Client): $($row.DeviceName)" -Action 'inventory-fix' -Result failure -Reason 'fix-failed'
            }
        }
    }
    if ($Summary) {
        foreach ($group in ($ordered | Group-Object Client | Sort-Object Name)) {
            $g = @($group.Group)
            [pscustomobject]@{
                PSTypeName = 'MspAutomation.InventorySummary'; Client = $group.Name; Devices = @($g | Where-Object { $_.Kind -in 'Ok', 'Missing', 'Mismatch' }).Count
                Ok = @($g | Where-Object Kind -EQ 'Ok').Count; Missing = @($g | Where-Object Kind -EQ 'Missing').Count; Mismatch = @($g | Where-Object Kind -EQ 'Mismatch').Count
                Extra = @($g | Where-Object Kind -EQ 'Extra').Count; Duplicate = @($g | Where-Object Kind -EQ 'Duplicate').Count; Unmapped = @($g | Where-Object Kind -EQ 'Unmapped').Count
                SoftwareDrift = @($g | Where-Object { $_.SoftwareMissing.Count -gt 0 -or $_.SoftwareForbidden.Count -gt 0 }).Count; Fixed = @($g | Where-Object { $_.FixVerified -eq $true }).Count
            }
        }
        return
    }
    $ordered
}
