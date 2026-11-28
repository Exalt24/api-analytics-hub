function Get-MspSeverityLevel {
    <#
    .SYNOPSIS
        The priority level (1 is most urgent) for an alert severity, one step more urgent per failed automatic attempt, never above level 1.
    #>
    [CmdletBinding()]
    [OutputType([int])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Rules,
        [AllowNull()][string]$Severity,
        [switch]$AttemptFailed
    )
    $level = [int]$Rules.defaultLevel
    if ($Severity) {
        $mapped = $Rules.severityLevel.PSObject.Properties[$Severity.ToUpperInvariant()]
        if ($mapped) { $level = [int]$mapped.Value }
    }
    if ($AttemptFailed) { $level = [math]::Max(1, $level - [int]$Rules.failedAttemptEscalation) }
    return $level
}

function Get-MspPriorityId {
    <#
    .SYNOPSIS
        The ConnectWise priority id the rules file gives a level.
    #>
    [CmdletBinding()]
    [OutputType([int])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Rules,
        [Parameter(Mandatory)][int]$Level
    )
    return [int](@($Rules.priorityLevels) | Where-Object { [int]$_.level -eq $Level } | Select-Object -First 1).id
}

function Get-MspLevelOfPriority {
    <#
    .SYNOPSIS
        The level of a ticket's priority object, or 99 (the least urgent) when it has none or one the rules file does not know.
    #>
    [CmdletBinding()]
    [OutputType([int])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Rules,
        [AllowNull()][object]$Priority
    )
    $id = Get-MspProperty -InputObject $Priority -Name 'id' -Default $null
    if ($null -eq $id) { return 99 }
    $row = @($Rules.priorityLevels) | Where-Object { [int]$_.id -eq [int]$id } | Select-Object -First 1
    if ($null -eq $row) { return 99 }
    return [int]$row.level
}
