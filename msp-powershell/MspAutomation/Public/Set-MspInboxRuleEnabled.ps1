function Set-MspInboxRuleEnabled {
    <#
    .SYNOPSIS
        Switches one inbox rule on or off through Microsoft Graph and reports the change only after reading the rule again. Switching a rule off keeps it, so it can be switched back on.
    .DESCRIPTION
        Reads the rule (GET /users/{id}/mailFolders/inbox/messageRules/{ruleId}), and when it already has the wanted state returns NoChange without writing. Otherwise PATCHes isEnabled, reads the rule once more and
        returns Complete only when the fresh read shows the wanted state; a different state is Mismatch, a refused write is Failed, a rule that does not exist is NotFound. -WhatIf reads and plans and writes nothing.
        The undo is the same call with the opposite -Enabled. Deleting the rule is deliberately not offered: the rule is evidence.
    .PARAMETER Session
        A session from Connect-MspGraph.
    .PARAMETER UserPrincipalName
        The mailbox owner's principal name or id.
    .PARAMETER RuleId
        The rule's id, from Get-MspInboxRuleFinding.
    .PARAMETER Enabled
        The wanted state: $false switches the rule off, $true switches it on.
    .EXAMPLE
        Set-MspInboxRuleEnabled -Session $graph -UserPrincipalName 'ada@acme.example' -RuleId 'AQAAAJ=' -Enabled $false -WhatIf
    .OUTPUTS
        One result: UserPrincipalName, RuleId, Name, Before, After, Outcome (Complete, NoChange, Mismatch, Failed, NotFound or WhatIf).
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidatePattern('^[^/\\?#\s]+$')][string]$UserPrincipalName,
        [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9_=\-]+$')][string]$RuleId,
        [Parameter(Mandatory)][bool]$Enabled
    )
    $key = [uri]::EscapeDataString($UserPrincipalName)
    $path = "/users/$key/mailFolders/inbox/messageRules/$RuleId"
    $result = {
        param([string]$Outcome, $Name, $Before, $After)
        [pscustomobject]@{ PSTypeName = 'MspAutomation.InboxRuleChange'; UserPrincipalName = $UserPrincipalName; RuleId = $RuleId; Name = [string]$Name; Before = $Before; After = $After; Outcome = $Outcome }
    }
    $read = Invoke-MspGraphRequest -Session $Session -Method GET -Path $path
    if ($read.StatusCode -eq 404) { return & $result 'NotFound' '' $null $null }
    if ($read.StatusCode -ne 200) { throw "Graph answered $($read.StatusCode) when the rule was read." }
    $rule = ConvertFrom-MspJson -Content $read.Content -What 'Graph'
    $name = [string](Get-MspProperty -InputObject $rule -Name 'displayName' -Default '')
    $before = [bool](Get-MspProperty -InputObject $rule -Name 'isEnabled' -Default $false)
    if ($before -eq $Enabled) { return & $result 'NoChange' $name $before $before }
    if (-not $PSCmdlet.ShouldProcess("$UserPrincipalName rule '$name'", "set isEnabled to $Enabled")) { return & $result 'WhatIf' $name $before $before }
    try {
        $write = Invoke-MspGraphRequest -Session $Session -Method PATCH -Path $path -Body ([ordered]@{ isEnabled = $Enabled })
        Assert-MspGraphWrite -Response $write -Expect 200 -What 'the rule state was changed'
    }
    catch {
        return & $result 'Failed' $name $before $null
    }
    $again = Invoke-MspGraphRequest -Session $Session -Method GET -Path $path
    if ($again.StatusCode -ne 200) { return & $result 'Mismatch' $name $before $null }
    $after = [bool](Get-MspProperty -InputObject (ConvertFrom-MspJson -Content $again.Content -What 'Graph') -Name 'isEnabled' -Default $false)
    return & $result $(if ($after -eq $Enabled) { 'Complete' } else { 'Mismatch' }) $name $before $after
}
