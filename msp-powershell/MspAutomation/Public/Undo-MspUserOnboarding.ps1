function Undo-MspUserOnboarding {
    <#
    .SYNOPSIS
        Rolls an onboarding back: removes the groups and licences that run added and blocks the account's sign in, then re-reads the user and reports only what it read back.
    .DESCRIPTION
        It undoes exactly what the onboarding result's Changes say was done and nothing else, in reverse order: remove-group:<id> for each group added (DELETE /groups/{id}/members/{id}/$ref), remove-licenses
        for the licences assigned (POST /users/{id}/assignLicense with removeLicenses), then block-sign-in (PATCH accountEnabled false). The account is blocked, never deleted: a deleted user is outside what
        the saved pages let this module restore. The manager is not removed (the saved pages show how to assign a manager and not how to clear one) and the result says so in NotDone.
        A result with no created user has nothing to undo (Refused, nothing-to-undo). Facts: group-removed:<id> (no longer a member), licence-removed:<skuId> (no longer directly assigned) and account-blocked,
        retried up to verifyAttempts times. Supports -WhatIf and -Confirm.
    .PARAMETER Session
        A session from Connect-MspGraph.
    .PARAMETER Result
        The result of Invoke-MspUserOnboarding.
    .PARAMETER RulesPath
        A rules file other than the module's own (only verifyAttempts and verifyDelaySeconds are read).
    .PARAMETER RunLog
        A run log file to append the rollback's record to.
    .EXAMPLE
        Undo-MspUserOnboarding -Session $graph -Result $onboarded -WhatIf
    .OUTPUTS
        One result with the same fields as Invoke-MspUserOnboarding (Operation is undo-onboard).
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][pscustomobject]$Result,
        [string]$RulesPath,
        [string]$RunLog
    )
    $rules = if ($RulesPath) { Get-MspDataFile -Name onboarding -Path $RulesPath } else { Get-MspDataFile -Name onboarding }
    $runId = [guid]::NewGuid().ToString('N').Substring(0, 12)
    $upn = [string]$Result.UserPrincipalName
    $userId = [string]$Result.UserId
    $changes = @($Result.Changes)
    if (-not $userId -or @($changes | Where-Object { $_.Kind -eq 'user' }).Count -eq 0) {
        $r = Get-MspLifecycleResult -Operation undo-onboard -UserPrincipalName $upn -Outcome Refused -Reason 'nothing-to-undo'
        Write-MspLifecycleLog -Path $RunLog -RunId $runId -FunctionName 'Undo-MspUserOnboarding' -Kind rollback -Action 'rollback' -Result $r
        return $r
    }
    $groupIds = @($changes | Where-Object { $_.Kind -eq 'group' } | ForEach-Object { [string]$_.Id })
    [array]::Reverse($groupIds)
    $skuIds = @($changes | Where-Object { $_.Kind -eq 'licenses' } | ForEach-Object { $_.SkuIds } | ForEach-Object { [string]$_ })
    $info = @()
    if (@($changes | Where-Object { $_.Kind -eq 'manager' }).Count -gt 0) { $info += 'manager-not-removable' }

    $plan = [System.Collections.Generic.List[string]]::new()
    foreach ($g in $groupIds) { $plan.Add("remove-group:$g") }
    if ($skuIds.Count -gt 0) { $plan.Add('remove-licenses') }
    $plan.Add('block-sign-in')
    if (-not $PSCmdlet.ShouldProcess($upn, "undo the onboarding ($($plan.Count) steps)")) {
        return Get-MspLifecycleResult -Operation undo-onboard -UserPrincipalName $upn -UserId $userId -Outcome WhatIf -Reason 'would-run' -Steps @($plan | ForEach-Object { Get-MspStep -Name $_ -Status WhatIf }) -NotDone $info
    }

    $steps = [System.Collections.Generic.List[object]]::new()
    $stopped = $false
    foreach ($name in $plan) {
        if ($stopped) { $steps.Add((Get-MspStep -Name $name -Status NotRun)); continue }
        $step = switch -Wildcard ($name) {
            'remove-group:*' {
                $gid = $name.Substring('remove-group:'.Length)
                Invoke-MspGraphStep -Name $name -Action {
                    $response = Invoke-MspGraphRequest -Session $Session -Method DELETE -Path "/groups/$gid/members/$userId/`$ref"
                    Assert-MspGraphWrite -Response $response -Expect 204 -What 'the user was removed from a group'
                }
            }
            'remove-licenses' {
                Invoke-MspGraphStep -Name $name -Action {
                    $response = Invoke-MspGraphRequest -Session $Session -Method POST -Path "/users/$userId/assignLicense" -Body ([ordered]@{ addLicenses = @(); removeLicenses = @($skuIds) })
                    Assert-MspGraphWrite -Response $response -Expect 200 -What 'licences were removed'
                }
            }
            'block-sign-in' {
                Invoke-MspGraphStep -Name $name -Action {
                    $response = Invoke-MspGraphRequest -Session $Session -Method PATCH -Path "/users/$userId" -Body ([ordered]@{ accountEnabled = $false })
                    Assert-MspGraphWrite -Response $response -Expect 204 -What 'sign in was blocked'
                }
            }
        }
        $steps.Add($step)
        if ($step.Status -eq 'Failed') { $stopped = $true }
    }
    $verify = [pscustomobject]@{ Facts = @(); Attempts = 0 }
    if (-not $stopped) {
        $builder = {
            param($state)
            if (-not $state.Found) { return @(Get-MspFact -Name 'user-exists' -Expected $true -Observed $false) }
            $out = [System.Collections.Generic.List[object]]::new()
            foreach ($g in $groupIds) { $out.Add((Get-MspFact -Name "group-removed:$g" -Expected 'absent' -Observed $(if (@($state.Groups | ForEach-Object { $_.Id }) -contains $g) { 'present' } else { 'absent' }))) }
            foreach ($s in $skuIds) { $out.Add((Get-MspFact -Name "licence-removed:$s" -Expected 'absent' -Observed $(if ($state.DirectLicenses -contains $s) { 'present' } else { 'absent' }))) }
            $out.Add((Get-MspFact -Name 'account-blocked' -Expected $false -Observed $state.Enabled))
            $out.ToArray()
        }
        $verify = Invoke-MspLifecycleVerify -Session $Session -UserKey $userId -FactBuilder $builder -Attempts ([int]$rules.verifyAttempts) -DelaySeconds ([double]$rules.verifyDelaySeconds)
    }
    $outcome = Get-MspLifecycleOutcome -Steps $steps.ToArray() -Facts @($verify.Facts) -NotDone @()
    $failedStep = @($steps | Where-Object { $_.Status -eq 'Failed' }) | Select-Object -First 1
    $reason = if ($failedStep) { "step:$($failedStep.Name)" } elseif ($outcome -eq 'Complete') { 'verified' } else { 'facts:' + (@($verify.Facts | Where-Object { $_.Status -ne 'Verified' } | ForEach-Object { $_.Name }) -join ',') }
    $result = Get-MspLifecycleResult -Operation undo-onboard -UserPrincipalName $upn -UserId $userId -Outcome $outcome -Reason $reason -Steps $steps.ToArray() -Facts @($verify.Facts) -NotDone $info -Checks $verify.Attempts
    Write-MspLifecycleLog -Path $RunLog -RunId $runId -FunctionName 'Undo-MspUserOnboarding' -Kind rollback -Action 'rollback' -Result $result
    $result
}
