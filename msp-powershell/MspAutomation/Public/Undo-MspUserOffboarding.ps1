function Undo-MspUserOffboarding {
    <#
    .SYNOPSIS
        Rolls an offboarding back from its snapshot: re-enables the account, gives back the directly assigned licences and the group memberships it removed, then re-reads the user and reports only what it read back.
    .DESCRIPTION
        The snapshot is the one Invoke-MspUserOffboarding returned (or saved with -SnapshotPath). Steps: enable-account (PATCH accountEnabled true, when the snapshot had it enabled and it is blocked now),
        restore-licenses (POST /users/{id}/assignLicense with the snapshot's direct licences and their disabledPlans, the ones not held now) and restore-group:<id> for each group the user was in that is not
        dynamic and not a member now (POST /groups/{id}/members/$ref). A licence inherited from a group comes back with the membership. Facts: account-enabled, licence-restored:<skuId>,
        group-restored:<id>, retried up to verifyAttempts times.
        What cannot be undone is said in NotDone: the sign in sessions that were revoked (users sign in again), and a dynamic group membership (Microsoft's rule decides it). A snapshot that is not version 1 or
        lacks its user is Refused (bad-snapshot), and a user that no longer exists is Refused (not-found). Supports -WhatIf and -Confirm.
    .PARAMETER Session
        A session from Connect-MspGraph.
    .PARAMETER Snapshot
        The snapshot object from Invoke-MspUserOffboarding.
    .PARAMETER SnapshotPath
        A snapshot saved as JSON, instead of the object.
    .PARAMETER RulesPath
        A rules file other than the module's own (only verifyAttempts and verifyDelaySeconds are read).
    .PARAMETER RunLog
        A run log file to append the rollback's record to.
    .EXAMPLE
        Undo-MspUserOffboarding -Session $graph -SnapshotPath ./ada-snapshot.json -WhatIf
    .OUTPUTS
        One result with the same fields as Invoke-MspUserOffboarding (Operation is undo-offboard).
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium', DefaultParameterSetName = 'Object')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory, ParameterSetName = 'Object')][pscustomobject]$Snapshot,
        [Parameter(Mandatory, ParameterSetName = 'Path')][string]$SnapshotPath,
        [string]$RulesPath,
        [string]$RunLog
    )
    $rules = if ($RulesPath) { Get-MspDataFile -Name onboarding -Path $RulesPath } else { Get-MspDataFile -Name onboarding }
    $runId = [guid]::NewGuid().ToString('N').Substring(0, 12)
    if ($PSCmdlet.ParameterSetName -eq 'Path') { $Snapshot = ConvertFrom-MspJson -Content (Get-Content -LiteralPath $SnapshotPath -Raw -Encoding utf8) -What 'The snapshot file' }
    $refuse = {
        param([string]$Why)
        $r = Get-MspLifecycleResult -Operation undo-offboard -UserPrincipalName ([string](Get-MspProperty -InputObject $Snapshot -Name 'UserPrincipalName' -Default '')) -Outcome Refused -Reason $Why
        Write-MspLifecycleLog -Path $RunLog -RunId $runId -FunctionName 'Undo-MspUserOffboarding' -Kind rollback -Action 'rollback' -Result $r
        $r
    }
    if ((Get-MspProperty -InputObject $Snapshot -Name 'Version' -Default 0) -ne 1 -or -not (Get-MspProperty -InputObject $Snapshot -Name 'UserId' -Default '')) { return & $refuse 'bad-snapshot' }
    $userId = [string]$Snapshot.UserId
    $upn = [string]$Snapshot.UserPrincipalName
    $now = Get-MspGraphUserState -Session $Session -UserKey $userId
    if (-not $now.Found) { return & $refuse 'not-found' }

    $wasEnabled = [bool]$Snapshot.AccountEnabled
    $heldNow = @($now.DirectLicenses)
    $licenses = @(@($Snapshot.DirectLicenses) | Where-Object { $heldNow -notcontains [string]$_.skuId })
    $memberNow = @($now.Groups | ForEach-Object { $_.Id })
    $groups = @(@($Snapshot.Groups) | Where-Object { -not [bool]$_.dynamic -and $memberNow -notcontains [string]$_.id } | ForEach-Object { [string]$_.id })
    $info = @('sessions-revocation-not-undone')
    $blocking = @(@($Snapshot.Groups) | Where-Object { [bool]$_.dynamic -and $memberNow -notcontains [string]$_.id } | ForEach-Object { "dynamic-membership:$($_.id)" })

    $plan = [System.Collections.Generic.List[string]]::new()
    if ($wasEnabled -and -not $now.Enabled) { $plan.Add('enable-account') }
    if ($licenses.Count -gt 0) { $plan.Add('restore-licenses') }
    foreach ($g in $groups) { $plan.Add("restore-group:$g") }
    if (-not $PSCmdlet.ShouldProcess($upn, "undo the offboarding ($($plan.Count) steps)")) {
        return Get-MspLifecycleResult -Operation undo-offboard -UserPrincipalName $upn -UserId $userId -Outcome WhatIf -Reason 'would-run' -Steps @($plan | ForEach-Object { Get-MspStep -Name $_ -Status WhatIf }) -NotDone ($blocking + $info)
    }
    $steps = [System.Collections.Generic.List[object]]::new()
    $stopped = $false
    foreach ($name in $plan) {
        if ($stopped) { $steps.Add((Get-MspStep -Name $name -Status NotRun)); continue }
        $step = switch -Wildcard ($name) {
            'enable-account' {
                Invoke-MspGraphStep -Name $name -Action {
                    $response = Invoke-MspGraphRequest -Session $Session -Method PATCH -Path "/users/$userId" -Body ([ordered]@{ accountEnabled = $true })
                    Assert-MspGraphWrite -Response $response -Expect 204 -What 'the account was enabled'
                }
            }
            'restore-licenses' {
                Invoke-MspGraphStep -Name $name -Action {
                    $add = @($licenses | ForEach-Object { [ordered]@{ skuId = [string]$_.skuId; disabledPlans = @($_.disabledPlans) } })
                    $response = Invoke-MspGraphRequest -Session $Session -Method POST -Path "/users/$userId/assignLicense" -Body ([ordered]@{ addLicenses = $add; removeLicenses = @() })
                    Assert-MspGraphWrite -Response $response -Expect 200 -What 'licences were restored'
                }
            }
            'restore-group:*' {
                $gid = $name.Substring('restore-group:'.Length)
                Invoke-MspGraphStep -Name $name -Action {
                    $response = Invoke-MspGraphRequest -Session $Session -Method POST -Path "/groups/$gid/members/`$ref" -Body ([ordered]@{ '@odata.id' = "$($Session.BaseUrl)/v1.0/directoryObjects/$userId" })
                    Assert-MspGraphWrite -Response $response -Expect 204 -What 'the user was added back to a group'
                }
            }
        }
        $steps.Add($step)
        if ($step.Status -eq 'Failed') { $stopped = $true }
    }
    $verify = [pscustomobject]@{ Facts = @(); Attempts = 0 }
    if (-not $stopped) {
        $builder = {
            param($fresh)
            if (-not $fresh.Found) { return @(Get-MspFact -Name 'user-exists' -Expected $true -Observed $false) }
            $out = [System.Collections.Generic.List[object]]::new()
            if ($wasEnabled) { $out.Add((Get-MspFact -Name 'account-enabled' -Expected $true -Observed $fresh.Enabled)) }
            foreach ($l in @(@($Snapshot.DirectLicenses))) { $out.Add((Get-MspFact -Name "licence-restored:$($l.skuId)" -Expected 'present' -Observed $(if ($fresh.Licenses -contains [string]$l.skuId) { 'present' } else { 'absent' }))) }
            foreach ($g in @(@($Snapshot.Groups) | Where-Object { -not [bool]$_.dynamic })) { $out.Add((Get-MspFact -Name "group-restored:$($g.id)" -Expected 'member' -Observed $(if (@($fresh.Groups | ForEach-Object { $_.Id }) -contains [string]$g.id) { 'member' } else { 'not-member' }))) }
            $out.ToArray()
        }
        $verify = Invoke-MspLifecycleVerify -Session $Session -UserKey $userId -FactBuilder $builder -Attempts ([int]$rules.verifyAttempts) -DelaySeconds ([double]$rules.verifyDelaySeconds)
    }
    $outcome = Get-MspLifecycleOutcome -Steps $steps.ToArray() -Facts @($verify.Facts) -NotDone $blocking
    $failedStep = @($steps | Where-Object { $_.Status -eq 'Failed' }) | Select-Object -First 1
    $reason = if ($failedStep) { "step:$($failedStep.Name)" } elseif ($outcome -eq 'Complete') { 'verified' } elseif ($blocking.Count -gt 0 -and @($verify.Facts | Where-Object { $_.Status -ne 'Verified' }).Count -eq 0) { 'dynamic-membership' } else { 'facts:' + (@($verify.Facts | Where-Object { $_.Status -ne 'Verified' } | ForEach-Object { $_.Name }) -join ',') }
    $result = Get-MspLifecycleResult -Operation undo-offboard -UserPrincipalName $upn -UserId $userId -Outcome $outcome -Reason $reason -Steps $steps.ToArray() -Facts @($verify.Facts) -NotDone ($blocking + $info) -Checks $verify.Attempts
    Write-MspLifecycleLog -Path $RunLog -RunId $runId -FunctionName 'Undo-MspUserOffboarding' -Kind rollback -Action 'rollback' -Result $result
    $result
}
