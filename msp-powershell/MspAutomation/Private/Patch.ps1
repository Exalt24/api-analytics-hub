function ConvertTo-MspPatchRow {
    <#
    .SYNOPSIS
        One patch as NinjaOne returned it, in one shape for both kinds: Id, Name, Type, Severity (the impact, for a software patch) and Status. A missing field is an empty string.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Patch,
        [Parameter(Mandatory)][ValidateSet('Os', 'Software')][string]$Kind
    )
    $nameField, $severityField = if ($Kind -eq 'Os') { 'name', 'severity' } else { 'title', 'impact' }
    [pscustomobject]@{
        PSTypeName = 'MspAutomation.PatchRow'
        Id         = [string](Get-MspProperty -InputObject $Patch -Name 'id' -Default '')
        Name       = [string](Get-MspProperty -InputObject $Patch -Name $nameField -Default '')
        Type       = [string](Get-MspProperty -InputObject $Patch -Name 'type' -Default '')
        Severity   = [string](Get-MspProperty -InputObject $Patch -Name $severityField -Default '')
        Status     = [string](Get-MspProperty -InputObject $Patch -Name 'status' -Default '')
    }
}

function Test-MspPatchMatcher {
    <#
    .SYNOPSIS
        True when a patch's type and severity satisfy a matcher: every list the matcher holds (types, severities) contains the patch's value, compared without regard to case. A list the matcher lacks matches anything.
    #>
    [CmdletBinding()]
    [OutputType([bool])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Matcher,
        [AllowEmptyString()][string]$Type,
        [AllowEmptyString()][string]$Severity
    )
    $types = Get-MspProperty -InputObject $Matcher -Name 'types' -Default $null
    $severities = Get-MspProperty -InputObject $Matcher -Name 'severities' -Default $null
    if ($null -ne $types -and @($types | Where-Object { $_ -ieq $Type }).Count -eq 0) { return $false }
    if ($null -ne $severities -and @($severities | Where-Object { $_ -ieq $Severity }).Count -eq 0) { return $false }
    return $true
}

function Get-MspBlackout {
    <#
    .SYNOPSIS
        The reason of the first blackout that covers an instant for a tier, or $null. A blackout covers a calendar date range (both ends inclusive) read in the blackout's own UTC offset.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Policy,
        [Parameter(Mandatory)][string]$Tier,
        [Parameter(Mandatory)][datetimeoffset]$At
    )
    foreach ($b in @($Policy.blackouts)) {
        if (@($b.tiers) -notcontains '*' -and @($b.tiers) -notcontains $Tier) { continue }
        $local = $At.ToOffset([timespan]::FromMinutes([int]$b.utcOffsetMinutes)).ToString('yyyy-MM-dd', [cultureinfo]::InvariantCulture)
        if ($local -ge $b.from -and $local -le $b.to) { return [string]$b.reason }
    }
    return $null
}
