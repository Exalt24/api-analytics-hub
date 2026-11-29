function Invoke-MspUserOnboarding {
    <#
    .SYNOPSIS
        Onboards a Microsoft 365 user through Microsoft Graph: creates the account, assigns the licences and adds the groups of a role, sets the manager, then re-reads every fact and reports as done only what it read back.
    .DESCRIPTION
        The role comes from data/onboarding_rules.json (licences by skuPartNumber, groups by id, whether a mailbox is expected). Before anything is written it reads and refuses (nothing is changed) when:
        the role is unknown (unknown-role), the user already exists (already-exists), the manager does not exist (manager-not-found), a licence of the role is not a subscription of the tenant that can be assigned to
        a user (unknown-sku:<part>), or has no free unit (no-free-licence:<part>), or the usage location is not a two letter country code (bad-usage-location).
        It then writes, in order: create-user (POST /users with accountEnabled true and the usage location), assign-licenses (POST /users/{id}/assignLicense), add-group:<id> for each group
        (POST /groups/{id}/members/$ref), set-manager (PUT /users/{id}/manager/$ref). A step that fails stops the run (the rest are NotRun); with -RollbackOnFailure the changes already made are undone.
        The completion report is a fresh read of the user (accountEnabled and the licences need $select, the pages say), its groups, its manager and, when the role expects one, its mailbox settings. Each expected
        fact is Verified, Mismatch or Unreadable, and the whole is retried up to verifyAttempts times because a mailbox can appear late. Outcome is Complete only when every fact is Verified.
        The saved Graph pages do not say how to create or convert a mailbox (a licence with an Exchange plan creates one; that is Exchange's doing), so the module only checks that mailbox settings can be read.
        -WhatIf reads, plans and writes nothing: the outcome is WhatIf. The undo is Undo-MspUserOnboarding.
    .PARAMETER Session
        A session from Connect-MspGraph.
    .PARAMETER UserPrincipalName
        The new user's principal name; its domain must be verified in the tenant.
    .PARAMETER DisplayName
        The name to show in the address book.
    .PARAMETER Role
        A role named in the rules file.
    .PARAMETER ManagerUserPrincipalName
        The manager's principal name or id. Optional.
    .PARAMETER UsageLocation
        Two letter country code. Defaults to the rules file's defaultUsageLocation.
    .PARAMETER InitialPassword
        The first password as a SecureString (the user must change it at the first sign in). It is never written to a message, a log or a result.
    .PARAMETER RulesPath
        A rules file other than the module's own.
    .PARAMETER RollbackOnFailure
        Undo the changes already made when a step fails.
    .PARAMETER RunLog
        A run log file to append the run's one record to.
    .EXAMPLE
        Invoke-MspUserOnboarding -Session $graph -UserPrincipalName 'ada@acme.example' -DisplayName 'Ada Reyes' -Role technician -InitialPassword $pw -WhatIf
    .OUTPUTS
        One result: Operation, UserPrincipalName, UserId, Outcome (Complete, Incomplete, Failed, Refused or WhatIf), Reason, Steps, Facts, Changes, NotDone, Checks and RolledBack.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [Parameter(Mandatory)][ValidatePattern('^[^@\s/\\?#]+@[^@\s/\\?#]+$')][string]$UserPrincipalName,
        [Parameter(Mandatory)][ValidateLength(1, 256)][string]$DisplayName,
        [Parameter(Mandatory)][ValidateLength(1, 64)][string]$Role,
        [ValidatePattern('^[^\s/\\?#]+$')][string]$ManagerUserPrincipalName,
        [string]$UsageLocation,
        [Parameter(Mandatory)][securestring]$InitialPassword,
        [string]$RulesPath,
        [switch]$RollbackOnFailure,
        [string]$RunLog
    )
    $rules = if ($RulesPath) { Get-MspDataFile -Name onboarding -Path $RulesPath } else { Get-MspDataFile -Name onboarding }
    $runId = [guid]::NewGuid().ToString('N').Substring(0, 12)
    $location = if ($UsageLocation) { $UsageLocation } else { [string]$rules.defaultUsageLocation }
    $refuse = {
        param([string]$Why)
        $r = Get-MspLifecycleResult -Operation onboard -UserPrincipalName $UserPrincipalName -Outcome Refused -Reason $Why
        Write-MspLifecycleLog -Path $RunLog -RunId $runId -FunctionName 'Invoke-MspUserOnboarding' -Kind onboarding -Action 'onboard-user' -Result $r
        $r
    }

    $roleRow = $rules.roles.PSObject.Properties[$Role]
    if ($null -eq $roleRow) { return & $refuse 'unknown-role' }
    if ($location -notmatch '^[A-Za-z]{2}$') { return & $refuse 'bad-usage-location' }
    $location = $location.ToUpperInvariant()
    $existing = Get-MspGraphUser -Session $Session -UserPrincipalName $UserPrincipalName
    if ($null -ne $existing) { return & $refuse 'already-exists' }
    $managerId = $null
    if ($ManagerUserPrincipalName) {
        $manager = Get-MspGraphUser -Session $Session -UserPrincipalName $ManagerUserPrincipalName
        if ($null -eq $manager) { return & $refuse 'manager-not-found' }
        $managerId = [string]$manager.id
    }
    $wanted = @($roleRow.Value.licenses)
    $skus = @()
    if ($wanted.Count -gt 0) {
        $skus = @(Get-MspSubscribedSku -Session $Session)
        foreach ($part in $wanted) {
            $sku = @($skus | Where-Object { $_.PartNumber -ieq $part -and $_.Assignable }) | Select-Object -First 1
            if ($null -eq $sku) { return & $refuse "unknown-sku:$part" }
            if ($sku.Free -lt 1) { return & $refuse "no-free-licence:$part" }
        }
    }
    $skuIds = @($wanted | ForEach-Object { $part = $_; (@($skus | Where-Object { $_.PartNumber -ieq $part -and $_.Assignable }) | Select-Object -First 1).SkuId })
    $groupIds = @(@($roleRow.Value.groups) | ForEach-Object { [string]$_.id })

    $plan = [System.Collections.Generic.List[string]]::new()
    $plan.Add('create-user')
    if ($skuIds.Count -gt 0) { $plan.Add('assign-licenses') }
    foreach ($g in $groupIds) { $plan.Add("add-group:$g") }
    if ($managerId) { $plan.Add('set-manager') }

    if (-not $PSCmdlet.ShouldProcess($UserPrincipalName, "onboard as $Role ($($plan.Count) steps)")) {
        return Get-MspLifecycleResult -Operation onboard -UserPrincipalName $UserPrincipalName -Outcome WhatIf -Reason 'would-run' -Steps @($plan | ForEach-Object { Get-MspStep -Name $_ -Status WhatIf })
    }

    $steps = [System.Collections.Generic.List[object]]::new()
    $changes = [System.Collections.Generic.List[object]]::new()
    $userId = ''
    $box = @{ id = '' }
    $stopped = $false
    foreach ($name in $plan) {
        if ($stopped) { $steps.Add((Get-MspStep -Name $name -Status NotRun)); continue }
        $step = switch -Wildcard ($name) {
            'create-user' {
                $secret = [System.Net.NetworkCredential]::new('', $InitialPassword).Password
                $body = [ordered]@{
                    accountEnabled = $true; displayName = $DisplayName; mailNickname = $UserPrincipalName.Split('@')[0]; userPrincipalName = $UserPrincipalName
                    usageLocation = $location; passwordProfile = [ordered]@{ forceChangePasswordNextSignIn = $true; password = $secret }
                }
                $made = Invoke-MspGraphStep -Name $name -Action {
                    $response = Invoke-MspGraphRequest -Session $Session -Method POST -Path '/users' -Body $body
                    Assert-MspGraphWrite -Response $response -Expect 201 -What 'the user was created'
                    $box.id = [string](ConvertFrom-MspJson -Content $response.Content -What 'Graph').id
                }
                if ($made.Status -eq 'Done') { $userId = $box.id; $changes.Add([pscustomobject]@{ Kind = 'user'; Id = $userId; SkuIds = @() }) }
                $made
            }
            'assign-licenses' {
                $made = Invoke-MspGraphStep -Name $name -Action {
                    $add = @($skuIds | ForEach-Object { [ordered]@{ skuId = $_; disabledPlans = @() } })
                    $response = Invoke-MspGraphRequest -Session $Session -Method POST -Path "/users/$userId/assignLicense" -Body ([ordered]@{ addLicenses = $add; removeLicenses = @() })
                    Assert-MspGraphWrite -Response $response -Expect 200 -What 'licences were assigned'
                }
                if ($made.Status -eq 'Done') { $changes.Add([pscustomobject]@{ Kind = 'licenses'; Id = $userId; SkuIds = $skuIds }) }
                $made
            }
            'add-group:*' {
                $gid = $name.Substring('add-group:'.Length)
                $made = Invoke-MspGraphStep -Name $name -Action {
                    $response = Invoke-MspGraphRequest -Session $Session -Method POST -Path "/groups/$gid/members/`$ref" -Body ([ordered]@{ '@odata.id' = "$($Session.BaseUrl)/v1.0/directoryObjects/$userId" })
                    Assert-MspGraphWrite -Response $response -Expect 204 -What 'the user was added to a group'
                }
                if ($made.Status -eq 'Done') { $changes.Add([pscustomobject]@{ Kind = 'group'; Id = $gid; SkuIds = @() }) }
                $made
            }
            'set-manager' {
                $made = Invoke-MspGraphStep -Name $name -Action {
                    $response = Invoke-MspGraphRequest -Session $Session -Method PUT -Path "/users/$userId/manager/`$ref" -Body ([ordered]@{ '@odata.id' = "$($Session.BaseUrl)/v1.0/users/$managerId" })
                    Assert-MspGraphWrite -Response $response -Expect 204 -What 'the manager was set'
                }
                if ($made.Status -eq 'Done') { $changes.Add([pscustomobject]@{ Kind = 'manager'; Id = $managerId; SkuIds = @() }) }
                $made
            }
        }
        $steps.Add($step)
        if ($step.Status -eq 'Failed') { $stopped = $true }
    }

    $expectedFacts = {
        param($state)
        if (-not $state.Found) { return @(Get-MspFact -Name 'user-exists' -Expected $true -Observed $false) }
        $out = [System.Collections.Generic.List[object]]::new()
        $out.Add((Get-MspFact -Name 'user-exists' -Expected $true -Observed $true))
        $out.Add((Get-MspFact -Name 'account-enabled' -Expected $true -Observed $state.Enabled))
        $out.Add((Get-MspFact -Name 'usage-location' -Expected $location -Observed $state.UsageLocation.ToUpperInvariant()))
        foreach ($part in $wanted) {
            $id = (@($skus | Where-Object { $_.PartNumber -ieq $part }) | Select-Object -First 1).SkuId
            $out.Add((Get-MspFact -Name "licence:$part" -Expected 'present' -Observed $(if ($state.Licenses -contains $id) { 'present' } else { 'absent' })))
        }
        foreach ($g in $groupIds) { $out.Add((Get-MspFact -Name "group:$g" -Expected 'member' -Observed $(if (@($state.Groups | ForEach-Object { $_.Id }) -contains $g) { 'member' } else { 'not-member' }))) }
        if ($managerId) { $out.Add((Get-MspFact -Name 'manager' -Expected $managerId -Observed $(if ($state.ManagerId) { $state.ManagerId } else { '' }))) }
        if ($roleRow.Value.mailbox) { $out.Add((Get-MspFact -Name 'mailbox' -Expected 'readable' -Observed $(if ($state.MailboxReadable) { 'readable' } else { 'not-readable' }))) }
        $out.ToArray()
    }
    $verify = [pscustomobject]@{ Facts = @(); Attempts = 0 }
    $failedStep = @($steps | Where-Object { $_.Status -eq 'Failed' }) | Select-Object -First 1
    if ($userId -and -not $failedStep) {
        $verify = Invoke-MspLifecycleVerify -Session $Session -UserKey $userId -FactBuilder $expectedFacts -Attempts ([int]$rules.verifyAttempts) -DelaySeconds ([double]$rules.verifyDelaySeconds) -Mailbox:([bool]$roleRow.Value.mailbox)
    }
    $outcome = Get-MspLifecycleOutcome -Steps $steps.ToArray() -Facts @($verify.Facts) -NotDone @()
    $reason = if ($failedStep) { "step:$($failedStep.Name)" } elseif ($outcome -eq 'Complete') { 'verified' } else { 'facts:' + (@($verify.Facts | Where-Object { $_.Status -ne 'Verified' } | ForEach-Object { $_.Name }) -join ',') }
    $result = Get-MspLifecycleResult -Operation onboard -UserPrincipalName $UserPrincipalName -UserId $userId -Outcome $outcome -Reason $reason -Steps $steps.ToArray() -Facts @($verify.Facts) -Changes $changes.ToArray() -Checks $verify.Attempts
    if ($failedStep -and $RollbackOnFailure) { $result.RolledBack = Undo-MspUserOnboarding -Session $Session -Result $result -RunLog $RunLog -Confirm:$false }
    Write-MspLifecycleLog -Path $RunLog -RunId $runId -FunctionName 'Invoke-MspUserOnboarding' -Kind onboarding -Action 'onboard-user' -Result $result
    $result
}
