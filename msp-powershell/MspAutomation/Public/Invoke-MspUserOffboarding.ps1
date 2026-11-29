function Invoke-MspUserOffboarding {
    <#
    .SYNOPSIS
        Offboards a Microsoft 365 user through Microsoft Graph: blocks sign in, revokes sign in sessions, removes the directly assigned licences and the group memberships, then re-reads every fact and reports only what it read back.
    .DESCRIPTION
        First it takes a snapshot of the user (account state, usage location, direct and inherited licences, groups with whether each is dynamic, manager, the sign in sessions valid-from time), returned in the result
        and optionally saved to -SnapshotPath: it is what Undo-MspUserOffboarding restores from. A user in the rules file's protectedUsers is Refused (protected-user), an unknown user is Refused (not-found), and a user
        already blocked with no direct licences, no inherited licences and no removable groups is Complete at once (already-offboarded) with nothing written.
        The steps run in the order data/onboarding_rules.json lists them: block-sign-in (PATCH accountEnabled false), revoke-sessions (POST /users/{id}/revokeSignInSessions), remove-licenses (POST
        /users/{id}/assignLicense with removeLicenses, for the licences assigned directly; a licence inherited from a group goes when the group membership does), and remove-group:<id> for each group (DELETE
        /groups/{id}/members/{id}/$ref). A group in keepGroups is left alone. A group with dynamic membership cannot lose a member (the saved page says so), so it is a Skipped step and the result is Incomplete
        (dynamic-membership) with the group in NotDone. A step that fails stops the run.
        The completion report is a fresh read, retried up to verifyAttempts times: account-blocked, sessions-revoked (the valid-from time moved later than the snapshot's), licence-removed:<skuId>,
        group-removed:<id> and inherited-licence-gone:<skuId> (a group licence is processed by Microsoft after the membership changes, the group page says, so it is retried). Complete means every fact is Verified.
        Not done, and listed in NotDone: converting or holding the mailbox (no saved Graph page says how) and clearing the manager. -WhatIf reads and plans and writes nothing. The undo is Undo-MspUserOffboarding.
    .PARAMETER Session
        A session from Connect-MspGraph.
    .PARAMETER UserPrincipalName
        The user's principal name or id.
    .PARAMETER RulesPath
        A rules file other than the module's own.
    .PARAMETER SnapshotPath
        Save the snapshot as JSON here before anything is changed.
    .PARAMETER RunLog
        A run log file to append the run's one record to.
    .EXAMPLE
        Invoke-MspUserOffboarding -Session $graph -UserPrincipalName 'ada@acme.example' -SnapshotPath ./ada-snapshot.json -WhatIf
    .OUTPUTS
        One result: Operation, UserPrincipalName, UserId, Outcome (Complete, Incomplete, Failed, Refused or WhatIf), Reason, Steps, Facts, NotDone, Snapshot and Checks.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidatePattern('^[^/\\?#\s]+$')][string]$UserPrincipalName,
        [string]$RulesPath,
        [string]$SnapshotPath,
        [string]$RunLog
    )
    $rules = if ($RulesPath) { Get-MspDataFile -Name onboarding -Path $RulesPath } else { Get-MspDataFile -Name onboarding }
    $runId = [guid]::NewGuid().ToString('N').Substring(0, 12)
    $refuse = {
        param([string]$Why)
        $r = Get-MspLifecycleResult -Operation offboard -UserPrincipalName $UserPrincipalName -Outcome Refused -Reason $Why
        Write-MspLifecycleLog -Path $RunLog -RunId $runId -FunctionName 'Invoke-MspUserOffboarding' -Kind offboarding -Action 'offboard-user' -Result $r
        $r
    }
    if (@($rules.offboarding.protectedUsers) -contains $UserPrincipalName) { return & $refuse 'protected-user' }
    $state = Get-MspGraphUserState -Session $Session -UserKey $UserPrincipalName
    if (-not $state.Found) { return & $refuse 'not-found' }
    if (@($rules.offboarding.protectedUsers) -contains $state.UserPrincipalName) { return & $refuse 'protected-user' }
    $userId = $state.Id
    $snapshot = [pscustomobject]@{
        Version = 1; TakenAt = (Get-MspNow).ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss'Z'"); UserId = $userId; UserPrincipalName = $state.UserPrincipalName
        AccountEnabled = [bool]$state.Enabled; UsageLocation = $state.UsageLocation
        DirectLicenses = @($state.DirectLicenses | ForEach-Object { [pscustomobject]@{ skuId = $_; disabledPlans = @($state.DisabledPlans[$_]) } })
        InheritedLicenses = @($state.InheritedLicenses | ForEach-Object { [pscustomobject]@{ skuId = $_.SkuId; groupId = $_.GroupId } })
        Groups = @($state.Groups | ForEach-Object { [pscustomobject]@{ id = $_.Id; name = $_.Name; dynamic = $_.Dynamic } })
        ManagerId = $state.ManagerId; SessionsValidFrom = $state.SessionsValidFrom
    }
    $keep = @($rules.offboarding.keepGroups)
    $removable = @($state.Groups | Where-Object { $keep -notcontains $_.Id })
    $dynamicGroups = @($removable | Where-Object { $_.Dynamic } | ForEach-Object { $_.Id })
    $info = @('mailbox-conversion-not-done')
    foreach ($g in @($state.Groups | Where-Object { $keep -contains $_.Id })) { $info += "kept-group:$($g.Id)" }
    if ($state.ManagerId) { $info += 'manager-not-cleared' }
    $blocking = @($dynamicGroups | ForEach-Object { "dynamic-membership:$_" })

    if (-not $state.Enabled -and $state.DirectLicenses.Count -eq 0 -and $state.InheritedLicenses.Count -eq 0 -and $removable.Count -eq 0) {
        $done = Get-MspLifecycleResult -Operation offboard -UserPrincipalName $state.UserPrincipalName -UserId $userId -Outcome Complete -Reason 'already-offboarded' -NotDone $info -Snapshot $snapshot
        Write-MspLifecycleLog -Path $RunLog -RunId $runId -FunctionName 'Invoke-MspUserOffboarding' -Kind offboarding -Action 'offboard-user' -Result $done
        return $done
    }

    # the plan: name, whether it runs or is skipped, and why a skipped one is skipped
    $plan = [System.Collections.Generic.List[object]]::new()
    foreach ($s in @($rules.offboarding.steps)) {
        switch ($s) {
            'block-sign-in' { $plan.Add([pscustomobject]@{ Name = $s; Run = [bool]$state.Enabled; Why = 'already-blocked' }) }
            'revoke-sessions' { $plan.Add([pscustomobject]@{ Name = $s; Run = $true; Why = '' }) }
            'remove-licenses' { $plan.Add([pscustomobject]@{ Name = $s; Run = ($state.DirectLicenses.Count -gt 0); Why = 'no-direct-licences' }) }
            'remove-groups' {
                foreach ($g in $removable) { $plan.Add([pscustomobject]@{ Name = "remove-group:$($g.Id)"; Run = (-not $g.Dynamic); Why = 'dynamic-membership' }) }
            }
        }
    }
    $runnable = @($plan | Where-Object { $_.Run })
    if (-not $PSCmdlet.ShouldProcess($state.UserPrincipalName, "offboard ($($runnable.Count) steps)")) {
        return Get-MspLifecycleResult -Operation offboard -UserPrincipalName $state.UserPrincipalName -UserId $userId -Outcome WhatIf -Reason 'would-run' -NotDone ($blocking + $info) -Snapshot $snapshot `
            -Steps @($plan | ForEach-Object { if ($_.Run) { Get-MspStep -Name $_.Name -Status WhatIf } else { Get-MspStep -Name $_.Name -Status Skipped -Detail $_.Why } })
    }
    if ($SnapshotPath) {
        $folder = Split-Path -Parent $SnapshotPath
        if ($folder -and -not (Test-Path -LiteralPath $folder)) { $null = New-Item -ItemType Directory -Path $folder -Force }
        [System.IO.File]::WriteAllText($SnapshotPath, (ConvertTo-Json -InputObject $snapshot -Depth 6), [System.Text.UTF8Encoding]::new($false))
    }

    $steps = [System.Collections.Generic.List[object]]::new()
    $stopped = $false
    $removedGroups = [System.Collections.Generic.List[string]]::new()
    foreach ($item in $plan) {
        $name = $item.Name
        if (-not $item.Run) { $steps.Add((Get-MspStep -Name $name -Status Skipped -Detail $item.Why)); continue }
        if ($stopped) { $steps.Add((Get-MspStep -Name $name -Status NotRun)); continue }
        $step = switch -Wildcard ($name) {
            'block-sign-in' {
                Invoke-MspGraphStep -Name $name -Action {
                    $response = Invoke-MspGraphRequest -Session $Session -Method PATCH -Path "/users/$userId" -Body ([ordered]@{ accountEnabled = $false })
                    Assert-MspGraphWrite -Response $response -Expect 204 -What 'sign in was blocked'
                }
            }
            'revoke-sessions' {
                Invoke-MspGraphStep -Name $name -Action {
                    $response = Invoke-MspGraphRequest -Session $Session -Method POST -Path "/users/$userId/revokeSignInSessions"
                    Assert-MspGraphWrite -Response $response -Expect 200, 204 -What 'sign in sessions were revoked'
                }
            }
            'remove-licenses' {
                Invoke-MspGraphStep -Name $name -Action {
                    $response = Invoke-MspGraphRequest -Session $Session -Method POST -Path "/users/$userId/assignLicense" -Body ([ordered]@{ addLicenses = @(); removeLicenses = @($state.DirectLicenses) })
                    Assert-MspGraphWrite -Response $response -Expect 200 -What 'licences were removed'
                }
            }
            'remove-group:*' {
                $gid = $name.Substring('remove-group:'.Length)
                $made = Invoke-MspGraphStep -Name $name -Action {
                    $response = Invoke-MspGraphRequest -Session $Session -Method DELETE -Path "/groups/$gid/members/$userId/`$ref"
                    Assert-MspGraphWrite -Response $response -Expect 204 -What 'the user was removed from a group'
                }
                if ($made.Status -eq 'Done') { $removedGroups.Add($gid) }
                $made
            }
        }
        $steps.Add($step)
        if ($step.Status -eq 'Failed') { $stopped = $true }
    }
    $verify = [pscustomobject]@{ Facts = @(); Attempts = 0 }
    if (-not $stopped) {
        $inheritedGone = @($state.InheritedLicenses | Where-Object { $removedGroups -contains $_.GroupId } | ForEach-Object { $_.SkuId })
        $removedSkus = @(if (@($steps | Where-Object { $_.Name -eq 'remove-licenses' -and $_.Status -eq 'Done' }).Count -gt 0) { $state.DirectLicenses })
        $blocked = @($steps | Where-Object { $_.Name -eq 'block-sign-in' -and $_.Status -eq 'Done' }).Count -gt 0
        $revoked = @($steps | Where-Object { $_.Name -eq 'revoke-sessions' -and $_.Status -eq 'Done' }).Count -gt 0
        $before = $snapshot.SessionsValidFrom
        $builder = {
            param($now)
            if (-not $now.Found) { return @(Get-MspFact -Name 'user-exists' -Expected $true -Observed $false) }
            $out = [System.Collections.Generic.List[object]]::new()
            if ($blocked) { $out.Add((Get-MspFact -Name 'account-blocked' -Expected $false -Observed $now.Enabled)) }
            if ($revoked) {
                $a = [datetimeoffset]::MinValue
                $b = [datetimeoffset]::MinValue
                $later = [datetimeoffset]::TryParse($now.SessionsValidFrom, [ref]$a) -and ([datetimeoffset]::TryParse($before, [ref]$b) -or -not $before) -and $a -gt $b
                $out.Add((Get-MspFact -Name 'sessions-revoked' -Expected 'later' -Observed $(if ($later) { 'later' } else { 'not-later' })))
            }
            foreach ($s in $removedSkus) { $out.Add((Get-MspFact -Name "licence-removed:$s" -Expected 'absent' -Observed $(if ($now.DirectLicenses -contains $s) { 'present' } else { 'absent' }))) }
            foreach ($g in $removedGroups) { $out.Add((Get-MspFact -Name "group-removed:$g" -Expected 'absent' -Observed $(if (@($now.Groups | ForEach-Object { $_.Id }) -contains $g) { 'present' } else { 'absent' }))) }
            foreach ($s in $inheritedGone) { $out.Add((Get-MspFact -Name "inherited-licence-gone:$s" -Expected 'absent' -Observed $(if ($now.Licenses -contains $s) { 'present' } else { 'absent' }))) }
            $out.ToArray()
        }
        $verify = Invoke-MspLifecycleVerify -Session $Session -UserKey $userId -FactBuilder $builder -Attempts ([int]$rules.verifyAttempts) -DelaySeconds ([double]$rules.verifyDelaySeconds)
    }
    $outcome = Get-MspLifecycleOutcome -Steps $steps.ToArray() -Facts @($verify.Facts) -NotDone $blocking
    $failedStep = @($steps | Where-Object { $_.Status -eq 'Failed' }) | Select-Object -First 1
    $reason = if ($failedStep) { "step:$($failedStep.Name)" } elseif ($outcome -eq 'Complete') { 'verified' } elseif ($blocking.Count -gt 0 -and @($verify.Facts | Where-Object { $_.Status -ne 'Verified' }).Count -eq 0) { 'dynamic-membership' } else { 'facts:' + (@($verify.Facts | Where-Object { $_.Status -ne 'Verified' } | ForEach-Object { $_.Name }) -join ',') }
    $result = Get-MspLifecycleResult -Operation offboard -UserPrincipalName $state.UserPrincipalName -UserId $userId -Outcome $outcome -Reason $reason -Steps $steps.ToArray() -Facts @($verify.Facts) -NotDone ($blocking + $info) -Snapshot $snapshot -Checks $verify.Attempts
    Write-MspLifecycleLog -Path $RunLog -RunId $runId -FunctionName 'Invoke-MspUserOffboarding' -Kind offboarding -Action 'offboard-user' -Result $result
    $result
}
