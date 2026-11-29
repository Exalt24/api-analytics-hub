function Get-MspSubscribedSku {
    <#
    .SYNOPSIS
        The tenant's commercial subscriptions (GET /subscribedSkus): skuId, skuPartNumber, whether it can be assigned to a user, and how many units are free (enabled prepaid units minus consumed units).
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session
    )
    foreach ($sku in @(Get-MspGraphCollection -Session $Session -Path '/subscribedSkus')) {
        $prepaid = Get-MspProperty -InputObject $sku -Name 'prepaidUnits' -Default $null
        [pscustomobject]@{
            SkuId      = [string](Get-MspProperty -InputObject $sku -Name 'skuId' -Default '')
            PartNumber = [string](Get-MspProperty -InputObject $sku -Name 'skuPartNumber' -Default '')
            Assignable = ((Get-MspProperty -InputObject $sku -Name 'appliesTo' -Default '') -eq 'User' -and (Get-MspProperty -InputObject $sku -Name 'capabilityStatus' -Default '') -eq 'Enabled')
            Free       = [int](Get-MspProperty -InputObject $prepaid -Name 'enabled' -Default 0) - [int](Get-MspProperty -InputObject $sku -Name 'consumedUnits' -Default 0)
        }
    }
}

function Invoke-MspLifecycleVerify {
    <#
    .SYNOPSIS
        Re-reads a user up to Attempts times (waiting DelaySeconds before every attempt after the first) and returns the facts of the last read, stopping early when every fact is Verified.
    .DESCRIPTION
        FactBuilder is called with the fresh user state and returns the facts. A read that throws gives one Unreadable fact named read-back, so a failed read never counts as done.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][string]$UserKey,
        [Parameter(Mandatory)][scriptblock]$FactBuilder,
        [Parameter(Mandatory)][int]$Attempts,
        [Parameter(Mandatory)][double]$DelaySeconds,
        [switch]$Mailbox
    )
    $facts = @()
    $state = $null
    $made = 0
    for ($i = 1; $i -le $Attempts; $i++) {
        if ($i -gt 1) { Wait-MspInterval -Seconds $DelaySeconds }
        $made = $i
        try {
            $state = Get-MspGraphUserState -Session $Session -UserKey $UserKey -Mailbox:$Mailbox
            $facts = @(& $FactBuilder $state)
        }
        catch {
            $facts = @(Get-MspFact -Name 'read-back' -Expected 'readable' -Observed (ConvertTo-MspSafeText -Text $_.Exception.Message) -Readable $false)
        }
        if (@($facts | Where-Object { $_.Status -ne 'Verified' }).Count -eq 0) { break }
    }
    [pscustomobject]@{ Facts = $facts; Attempts = $made; State = $state }
}

function Get-MspLifecycleOutcome {
    <#
    .SYNOPSIS
        Complete when no step failed and every fact is Verified and nothing was left undone, Failed when a step failed, otherwise Incomplete.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param(
        [Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Steps,
        [Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Facts,
        [Parameter(Mandatory)][AllowEmptyCollection()][string[]]$NotDone
    )
    if (@($Steps | Where-Object { $_.Status -eq 'Failed' }).Count -gt 0) { return 'Failed' }
    if (@($Facts | Where-Object { $_.Status -ne 'Verified' }).Count -gt 0 -or $NotDone.Count -gt 0) { return 'Incomplete' }
    return 'Complete'
}

function Get-MspLifecycleResult {
    <#
    .SYNOPSIS
        The result object every lifecycle function returns, with the same fields whatever the operation.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][string]$Operation,
        [Parameter(Mandatory)][string]$UserPrincipalName,
        [string]$UserId = '',
        [Parameter(Mandatory)][string]$Outcome,
        [string]$Reason = '',
        [object[]]$Steps = @(),
        [object[]]$Facts = @(),
        [object[]]$Changes = @(),
        [string[]]$NotDone = @(),
        [AllowNull()][object]$Snapshot = $null,
        [int]$Checks = 0,
        [AllowNull()][object]$RolledBack = $null
    )
    [pscustomobject]@{
        PSTypeName = 'MspAutomation.UserLifecycleResult'; Operation = $Operation; UserPrincipalName = $UserPrincipalName; UserId = $UserId; Outcome = $Outcome; Reason = $Reason
        Steps = @($Steps); Facts = @($Facts); Changes = @($Changes); NotDone = @($NotDone); Snapshot = $Snapshot; Checks = $Checks; RolledBack = $RolledBack
    }
}

function Write-MspLifecycleLog {
    <#
    .SYNOPSIS
        Writes the one run log record of a lifecycle result: Complete is a success, Incomplete and Failed are failures, Refused is refused, and a WhatIf run is not logged.
    #>
    [CmdletBinding()]
    [OutputType([void])]
    param(
        [AllowNull()][string]$Path,
        [Parameter(Mandatory)][string]$RunId,
        [Parameter(Mandatory)][string]$FunctionName,
        [Parameter(Mandatory)][ValidateSet('onboarding', 'offboarding', 'rollback')][string]$Kind,
        [Parameter(Mandatory)][string]$Action,
        [Parameter(Mandatory)][pscustomobject]$Result
    )
    $word = switch ($Result.Outcome) { 'Complete' { 'success' } 'Incomplete' { 'failure' } 'Failed' { 'failure' } 'Refused' { 'refused' } default { $null } }
    if (-not $word) { return }
    Write-MspRunLog -Path $Path -RunId $RunId -FunctionName $FunctionName -Kind $Kind -Target $Result.UserPrincipalName -Action $Action -Result $word -Reason $Result.Reason
}
