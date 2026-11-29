function Assert-MspCondition {
    <#
    .SYNOPSIS
        Throws a message when a rules file check fails. The one place a rules file error is worded, so every message starts with the file's name.
    #>
    [CmdletBinding()]
    [OutputType([void])]
    param(
        [Parameter(Mandatory)][bool]$Condition,
        [Parameter(Mandatory)][string]$Message
    )
    if (-not $Condition) { throw $Message }
}

function Test-MspWholeNumber {
    <#
    .SYNOPSIS
        True when a parsed JSON value is a whole number (not a string, not a decimal, not a boolean) inside the range.
    #>
    [CmdletBinding()]
    [OutputType([bool])]
    param(
        [AllowNull()][object]$Value,
        [long]$Minimum = [long]::MinValue,
        [long]$Maximum = [long]::MaxValue
    )
    if ($Value -isnot [int] -and $Value -isnot [long]) { return $false }
    return ([long]$Value -ge $Minimum -and [long]$Value -le $Maximum)
}

function Test-MspClockText {
    <#
    .SYNOPSIS
        True for a 24 hour clock time written HH:mm.
    #>
    [CmdletBinding()]
    [OutputType([bool])]
    param(
        [AllowNull()][object]$Value
    )
    return ($Value -is [string] -and $Value -match '^([01][0-9]|2[0-3]):[0-5][0-9]$')
}

function Test-MspDateText {
    <#
    .SYNOPSIS
        True for a calendar date written yyyy-MM-dd that exists.
    #>
    [CmdletBinding()]
    [OutputType([bool])]
    param(
        [AllowNull()][object]$Value
    )
    $parsed = [datetime]::MinValue
    return ($Value -is [string] -and [datetime]::TryParseExact($Value, 'yyyy-MM-dd', [cultureinfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::None, [ref]$parsed))
}

function Test-MspPatchMatcherList {
    <#
    .SYNOPSIS
        Checks a list of patch matchers ({types, severities}): each is an object with at least one non-empty list of non-empty strings and nothing else.
    #>
    [CmdletBinding()]
    [OutputType([void])]
    param(
        [AllowNull()][object]$Rules,
        [Parameter(Mandatory)][string]$Label
    )
    foreach ($rule in @($Rules)) {
        $names = @($rule.PSObject.Properties | ForEach-Object { $_.Name })
        Assert-MspCondition ($names.Count -gt 0 -and @($names | Where-Object { $_ -notin 'types', 'severities' }).Count -eq 0) "The patch policy rule in $Label may hold types and severities only, and at least one."
        foreach ($name in $names) {
            $list = @($rule.$name)
            Assert-MspCondition ($list.Count -gt 0 -and @($list | Where-Object { $_ -isnot [string] -or [string]::IsNullOrWhiteSpace($_) }).Count -eq 0) "The patch policy rule in $Label has an empty or non-text $name list."
        }
    }
}

function Get-MspDataFile {
    <#
    .SYNOPSIS
        Loads and checks one of the module's rules files (onboarding, patch, inventory, slo or timesaved). A malformed file throws when it loads, so a bad edit is found before a user, a device or a log is touched.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][ValidateSet('onboarding', 'patch', 'inventory', 'slo', 'timesaved')][string]$Name,
        [string]$Path
    )
    $file = @{ onboarding = 'onboarding_rules.json'; patch = 'patch_policy.json'; inventory = 'inventory_mapping.json'; slo = 'slo.json'; timesaved = 'time_saved.json' }[$Name]
    if (-not $Path) { $Path = Join-Path $script:MspModuleRoot "data/$file" }
    $data = ConvertFrom-MspJson -Content (Get-Content -LiteralPath $Path -Raw -Encoding utf8) -What "The $Name rules file"
    Assert-MspCondition ((Get-MspProperty -InputObject $data -Name 'version' -Default 0) -eq 1) "The $Name rules file must have version 1."

    switch ($Name) {
        'onboarding' {
            Assert-MspCondition ($data.defaultUsageLocation -is [string] -and $data.defaultUsageLocation -match '^[A-Za-z]{2}$') 'defaultUsageLocation must be a two letter country code.'
            Assert-MspCondition (Test-MspWholeNumber -Value $data.verifyAttempts -Minimum 1 -Maximum 10) 'verifyAttempts must be a whole number from 1 to 10.'
            Assert-MspCondition (Test-MspWholeNumber -Value $data.verifyDelaySeconds -Minimum 0 -Maximum 600) 'verifyDelaySeconds must be a whole number from 0 to 600.'
            $roles = @($data.roles.PSObject.Properties)
            Assert-MspCondition ($roles.Count -gt 0) 'The onboarding rules file has no roles.'
            foreach ($role in $roles) {
                $licenses = @($role.Value.licenses)
                Assert-MspCondition (@($licenses | Where-Object { $_ -isnot [string] -or [string]::IsNullOrWhiteSpace($_) }).Count -eq 0) "The role '$($role.Name)' lists a licence that is not a skuPartNumber."
                Assert-MspCondition (@($licenses | Select-Object -Unique).Count -eq $licenses.Count) "The role '$($role.Name)' lists a licence twice."
                Assert-MspCondition ($role.Value.mailbox -is [bool]) "The role '$($role.Name)' needs mailbox true or false."
                $ids = @(@($role.Value.groups) | ForEach-Object { $_.id })
                Assert-MspCondition (@($ids | Where-Object { $_ -isnot [string] -or [string]::IsNullOrWhiteSpace($_) }).Count -eq 0) "The role '$($role.Name)' has a group with no id."
                Assert-MspCondition (@($ids | Select-Object -Unique).Count -eq $ids.Count) "The role '$($role.Name)' lists a group twice."
            }
            $steps = @($data.offboarding.steps)
            $known = 'block-sign-in', 'revoke-sessions', 'remove-licenses', 'remove-groups'
            Assert-MspCondition (@($steps | Where-Object { $_ -notin $known }).Count -eq 0) "An offboarding step is not one of: $($known -join ', ')."
            Assert-MspCondition ($steps.Count -gt 0 -and @($steps | Select-Object -Unique).Count -eq $steps.Count) 'The offboarding steps must be a non-empty list with no step twice.'
            Assert-MspCondition (@(@($data.offboarding.keepGroups) + @($data.offboarding.protectedUsers) | Where-Object { $_ -isnot [string] }).Count -eq 0) 'keepGroups and protectedUsers are lists of text.'
        }
        'patch' {
            Assert-MspCondition (Test-MspWholeNumber -Value $data.verifyAttempts -Minimum 1 -Maximum 10) 'verifyAttempts must be a whole number from 1 to 10 (patch policy).'
            Assert-MspCondition (Test-MspWholeNumber -Value $data.verifyDelaySeconds -Minimum 0 -Maximum 600) 'verifyDelaySeconds must be a whole number from 0 to 600 (patch policy).'
            Assert-MspCondition ($data.setMaintenanceMode -is [bool]) 'setMaintenanceMode must be true or false.'
            Assert-MspCondition (@($data.pendingStatuses).Count -gt 0) 'pendingStatuses must not be empty.'
            $tiers = @($data.tiers.PSObject.Properties)
            Assert-MspCondition ($tiers.Count -gt 0) 'The patch policy has no tiers.'
            Assert-MspCondition ($null -ne $data.tiers.PSObject.Properties[[string]$data.defaultTier]) 'defaultTier is not a tier.'
            foreach ($tier in $tiers) {
                Assert-MspCondition (@($tier.Value.windows).Count -gt 0) "The tier '$($tier.Name)' has no maintenance window."
                foreach ($w in @($tier.Value.windows)) {
                    $days = @($w.days)
                    Assert-MspCondition ($days.Count -gt 0 -and @($days | Where-Object { $_ -notin 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun' }).Count -eq 0) "The tier '$($tier.Name)' has a window day that is not Mon to Sun."
                    Assert-MspCondition ((Test-MspClockText $w.start) -and (Test-MspClockText $w.end) -and $w.start -ne $w.end) "The tier '$($tier.Name)' has a window with a bad or empty time span."
                    Assert-MspCondition (Test-MspWholeNumber -Value $w.utcOffsetMinutes -Minimum -840 -Maximum 840) "The tier '$($tier.Name)' has a window with a bad utcOffsetMinutes."
                }
            }
            foreach ($client in $data.clientTiers.PSObject.Properties) { Assert-MspCondition ($null -ne $data.tiers.PSObject.Properties[[string]$client.Value]) "The client '$($client.Name)' names a tier that does not exist." }
            foreach ($b in @($data.blackouts)) {
                Assert-MspCondition ((Test-MspDateText $b.from) -and (Test-MspDateText $b.to) -and $b.from -le $b.to) 'A blackout needs from and to dates (yyyy-MM-dd), from not after to.'
                Assert-MspCondition (Test-MspWholeNumber -Value $b.utcOffsetMinutes -Minimum -840 -Maximum 840) 'A blackout needs a utcOffsetMinutes.'
                Assert-MspCondition (@($b.tiers).Count -gt 0 -and @($b.tiers | Where-Object { $_ -ne '*' -and $null -eq $data.tiers.PSObject.Properties[[string]$_] }).Count -eq 0) 'A blackout names a tier that does not exist.'
            }
            foreach ($kind in 'os', 'software') {
                foreach ($list in 'blocked', 'hold', 'auto') { Test-MspPatchMatcherList -Rules $data.approval.$kind.$list -Label "$kind.$list" }
            }
            Assert-MspCondition (Test-MspWholeNumber -Value $data.ticket.priorityId -Minimum 1) 'ticket.priorityId must be a whole number.'
            Assert-MspCondition ($data.ticket.marker -is [string] -and $data.ticket.marker -match '^[A-Z]{2,6}$') 'ticket.marker must be 2 to 6 capital letters.'
        }
        'inventory' {
            Assert-MspCondition ($data.matchKey.ninja -eq 'uid' -and $data.matchKey.connectwise -eq 'deviceIdentifier') 'matchKey must be uid and deviceIdentifier: the only pair this module compares.'
            $fields = @($data.fields)
            Assert-MspCondition ($fields.Count -gt 0) 'The inventory mapping has no fields.'
            $names = @($fields | ForEach-Object { $_.name })
            Assert-MspCondition (@($names | Select-Object -Unique).Count -eq $names.Count) 'The inventory mapping holds a field name twice.'
            foreach ($f in $fields) {
                Assert-MspCondition ($f.cw -in 'name', 'osType', 'osInfo', 'modelNumber', 'serialNumber', 'tagNumber', 'ipAddress', 'macAddress', 'activeFlag') "The field '$($f.name)' maps to a ConnectWise field the module cannot write: $($f.cw)."
                Assert-MspCondition ($f.ninja -in 'displayName', 'systemName', 'dnsName', 'nodeClass', 'approvalStatus') "The field '$($f.name)' reads a NinjaOne field the module does not take from the device list: $($f.ninja)."
            }
            Assert-MspCondition (@($data.companies.PSObject.Properties).Count -gt 0) 'The inventory mapping has no companies.'
            Assert-MspCondition (@($data.managedConfigurationTypeIds).Count -gt 0) 'managedConfigurationTypeIds must not be empty.'
            Assert-MspCondition (Test-MspWholeNumber -Value $data.configurationTypes.default -Minimum 1) 'configurationTypes needs a default type id.'
        }
        'slo' {
            foreach ($key in 'successRateTarget', 'rollbackSuccessTarget', 'autoResolveTarget') { Assert-MspCondition (Test-MspWholeNumber -Value $data.$key -Minimum 0 -Maximum 100) "$key must be a whole number from 0 to 100." }
            Assert-MspCondition (Test-MspWholeNumber -Value $data.minAttempts -Minimum 1) 'minAttempts must be a whole number of at least 1.'
        }
        'timesaved' {
            Assert-MspCondition ($data.assumption -is [string] -and $data.assumption -match 'ASSUMPTION') 'The minutes table must carry its ASSUMPTION label.'
            foreach ($row in $data.minutesPerAction.PSObject.Properties) { Assert-MspCondition (Test-MspWholeNumber -Value $row.Value -Minimum 0 -Maximum 1440) "The minutes for '$($row.Name)' must be a whole number from 0 to 1440." }
        }
    }
    return $data
}
