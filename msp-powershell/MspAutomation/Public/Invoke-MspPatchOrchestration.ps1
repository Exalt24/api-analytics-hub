function Invoke-MspPatchOrchestration {
    <#
    .SYNOPSIS
        Patch orchestration for NinjaOne devices: applies an approval policy, starts an apply only inside the client tier's maintenance window, proves the result by re-reading the device's pending patch list, and
        opens or updates a ConnectWise ticket only when the patching failed.
    .DESCRIPTION
        For each device, in the order given:
          1. The device is read (GET /v2/device/{id}); a device NinjaOne does not know is Refused. A session without the management scope is Refused for every device before any write.
          2. The pending list is read (os-patches or software-patches) and each patch NinjaOne counts as not installed (pendingStatuses in the policy) is judged by Resolve-MspPatchDecision.
             Installable = status APPROVED in NinjaOne and Allowed by the policy. If a patch NinjaOne has APPROVED is one the policy holds or blocks, nothing starts (HoldPolicy, approved-against-policy), because
             NinjaOne's apply route takes no body and cannot leave one patch out. Patches the policy allows but NinjaOne has not approved are AwaitingApproval: the saved API file has no route that approves a patch,
             so approval is read here, never written. No installable patch is NothingToApply.
          3. The tier comes from the device's organization (clientTiers, else defaultTier). A blackout is Blackout, outside the tier's windows is OutsideWindow (NextWindow says when), an offline device is Skipped.
          4. Inside the window: when setMaintenanceMode is on the maintenance window is set (PUT /v2/device/{id}/maintenance) until the window ends, then the apply job is submitted (POST /v2/device/{id}/patch/os/apply
             or /patch/software/apply), then the pending list is re-read up to verifyAttempts times (waiting verifyDelaySeconds before each). It is Verified only when no installable patch is still pending AND each one is
             in the installation history with status INSTALLED, and no patch the policy did not allow has been installed. Otherwise it is PatchFailed with a reason: unexpected-install, install-failed, still-pending,
             not-confirmed, apply-refused, apply-failed or maintenance-failed. The maintenance window is always cancelled afterwards and read back.
          5. A ticket is opened (or, when an open ticket whose summary starts with the marker "[NJP <device id>]" exists, a note is added) ONLY for PatchFailed.
        -WhatIf reads and decides and changes nothing: the outcome is WhatIf. There is no undo for an installed patch (the saved file has no uninstall route); Undo-MspPatchMaintenance reverses the maintenance window.
    .PARAMETER NinjaSession
        A session from Connect-NinjaOne signed in with the monitoring and management scopes.
    .PARAMETER ConnectWiseSession
        A session from Connect-ConnectWise.
    .PARAMETER DeviceId
        The devices to work on.
    .PARAMETER Kind
        Os (the default) or Software.
    .PARAMETER PolicyPath
        A patch policy file other than the module's own.
    .PARAMETER At
        The instant to judge windows by. Defaults to now.
    .PARAMETER RunLog
        A run log file to append one record per device to.
    .EXAMPLE
        Invoke-MspPatchOrchestration -NinjaSession $ninja -ConnectWiseSession $cw -DeviceId 12, 13 -RunLog ./run-log.jsonl -WhatIf
    .OUTPUTS
        One result per device: DeviceId, Device, Kind, Tier, Decision (Start, Hold or Skip), Reason, Outcome, Installable, AwaitingApproval, Held, Violations, Verified, Checks, TicketId, TicketAction,
        MaintenanceSet, MaintenanceCleared, NextWindow and Detail.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$NinjaSession,
        [Parameter(Mandatory)][pscustomobject]$ConnectWiseSession,
        [Parameter(Mandatory)][ValidateRange(1, [int]::MaxValue)][int[]]$DeviceId,
        [ValidateSet('Os', 'Software')][string]$Kind = 'Os',
        [string]$PolicyPath,
        [datetimeoffset]$At,
        [string]$RunLog
    )
    $policy = if ($PolicyPath) { Get-MspDataFile -Name patch -Path $PolicyPath } else { Get-MspDataFile -Name patch }
    $when = if ($PSBoundParameters.ContainsKey('At')) { $At } else { Get-MspNow }
    $runId = [guid]::NewGuid().ToString('N').Substring(0, 12)
    $hasScope = @($NinjaSession.Scope -split ' ') -contains 'management'
    $open = [System.Collections.Generic.List[object]]::new()
    $openRead = $false
    $word = $Kind.ToLowerInvariant()

    foreach ($id in $DeviceId) {
        $result = [ordered]@{
            PSTypeName = 'MspAutomation.PatchResult'; DeviceId = $id; Device = "device $id"; Kind = $Kind; Tier = $null; Decision = 'Skip'; Reason = ''; Outcome = ''
            Installable = @(); AwaitingApproval = @(); Held = @(); Violations = @(); Verified = @(); Checks = 0; TicketId = $null; TicketAction = 'None'
            MaintenanceSet = $false; MaintenanceCleared = $null; NextWindow = $null; Detail = ''
        }
        $device = $null
        if (-not $hasScope) { $result.Outcome, $result.Reason = 'Refused', 'scope-missing' }
        else {
            $device = Get-NinjaDevice -Session $NinjaSession -DeviceId $id
            if ($null -eq $device) { $result.Outcome, $result.Reason = 'Refused', 'device-not-found' }
        }
        if (-not $result.Outcome) {
            $result.Device = [string](Get-MspProperty -InputObject $device -Name 'displayName' -Default "device $id")
            $org = [string](Get-MspProperty -InputObject $device -Name 'organizationId' -Default '')
            $tier = [string](Get-MspProperty -InputObject $policy.clientTiers -Name $org -Default $policy.defaultTier)
            $result.Tier = $tier
            $pending = @(Get-NinjaDevicePatch -Session $NinjaSession -DeviceId $id -Kind $Kind | Resolve-MspPatchDecision -Kind $Kind -Policy $policy | Where-Object { $policy.pendingStatuses -contains $_.Status })
            $installable = @($pending | Where-Object { $_.Status -eq 'APPROVED' -and $_.Decision -eq 'Allowed' })
            $violations = @($pending | Where-Object { $_.Status -eq 'APPROVED' -and $_.Decision -ne 'Allowed' })
            $awaiting = @($pending | Where-Object { $_.Status -eq 'PENDING' -and $_.Decision -eq 'Allowed' })
            $held = @($pending | Where-Object { $_.Decision -ne 'Allowed' -and $_.Status -ne 'APPROVED' })
            $result.Installable = @($installable | ForEach-Object { $_.Id })
            $result.Violations = @($violations | ForEach-Object { $_.Id })
            $result.AwaitingApproval = @($awaiting | ForEach-Object { $_.Id })
            $result.Held = @($held | ForEach-Object { $_.Id })
            $check = Test-MspMaintenanceWindow -Policy $policy -Tier $tier -At $when
            $offline = [bool](Get-MspProperty -InputObject $device -Name 'offline' -Default $false)
            if ($violations.Count -gt 0) { $result.Decision, $result.Outcome, $result.Reason = 'Hold', 'HoldPolicy', 'approved-against-policy' }
            elseif ($installable.Count -eq 0) { $result.Outcome, $result.Reason = 'NothingToApply', $(if ($awaiting.Count -gt 0) { 'awaiting-approval' } else { 'no-approved-patch' }) }
            elseif ($check.Blackout) { $result.Outcome, $result.Reason = 'Blackout', 'blackout'; $result.NextWindow = $check.NextStart }
            elseif (-not $check.InWindow) { $result.Outcome, $result.Reason = 'OutsideWindow', 'outside-window'; $result.NextWindow = $check.NextStart }
            elseif ($offline) { $result.Outcome, $result.Reason = 'Skipped', 'device-offline' }
            elseif (-not $PSCmdlet.ShouldProcess("$($result.Device) ($Kind, tier $tier)", "apply $($installable.Count) approved patch(es) inside the maintenance window")) { $result.Decision, $result.Outcome, $result.Reason = 'Start', 'WhatIf', 'would-start' }
            else {
                $result.Decision = 'Start'
                $failure = $null
                if ($policy.setMaintenanceMode) {
                    try {
                        $result.MaintenanceSet = [bool](Set-NinjaDeviceMaintenance -Session $NinjaSession -DeviceId $id -Start $when -End $check.WindowEnd -DisabledFeature @($policy.maintenanceDisabledFeatures) -Reason 'MspAutomation patch run' -Confirm:$false)
                    }
                    catch { $failure = 'maintenance-failed'; $result.Detail = ConvertTo-MspSafeText -Text $_.Exception.Message }
                }
                if (-not $failure) {
                    try {
                        $null = Invoke-NinjaOneRequest -Session $NinjaSession -Path "/v2/device/$id/patch/$word/apply" -Method POST -Expect @(204)
                    }
                    catch {
                        $failure = if ($_.Exception.Message -like '*answered 400*') { 'apply-refused' } else { 'apply-failed' }
                        $result.Detail = ConvertTo-MspSafeText -Text $_.Exception.Message
                    }
                }
                if (-not $failure) {
                    $wantIds = @($installable | ForEach-Object { $_.Id })
                    $otherIds = @($pending | Where-Object { $wantIds -notcontains $_.Id } | ForEach-Object { $_.Id })
                    $verified = $false
                    $reasonNow = 'still-pending'
                    for ($i = 1; $i -le [int]$policy.verifyAttempts; $i++) {
                        Wait-MspInterval -Seconds ([double]$policy.verifyDelaySeconds)
                        $result.Checks = $i
                        $rows = @(Get-NinjaDevicePatch -Session $NinjaSession -DeviceId $id -Kind $Kind | ForEach-Object { ConvertTo-MspPatchRow -Patch $_ -Kind $Kind } | Where-Object { $policy.pendingStatuses -contains $_.Status })
                        $stillIds = @($rows | ForEach-Object { $_.Id })
                        $remaining = @($rows | Where-Object { $wantIds -contains $_.Id })
                        if ($remaining.Count -gt 0) { $reasonNow = if (@($remaining | Where-Object { $_.Status -eq 'FAILED' }).Count -gt 0) { 'install-failed' } else { 'still-pending' }; continue }
                        $history = @(Get-NinjaDevicePatch -Session $NinjaSession -DeviceId $id -Kind $Kind -Installed | ForEach-Object { ConvertTo-MspPatchRow -Patch $_ -Kind $Kind })
                        $installedIds = @($history | Where-Object { $_.Status -eq 'INSTALLED' } | ForEach-Object { $_.Id })
                        $unconfirmed = @($wantIds | Where-Object { $installedIds -notcontains $_ })
                        $unexpected = @($otherIds | Where-Object { $stillIds -notcontains $_ -and $installedIds -contains $_ })
                        if ($unexpected.Count -gt 0) { $reasonNow = 'unexpected-install'; $result.Detail = 'installed although the policy did not allow it: ' + ($unexpected -join ', '); break }
                        if ($unconfirmed.Count -gt 0) { $reasonNow = 'not-confirmed'; continue }
                        $verified = $true
                        break
                    }
                    if ($verified) { $result.Outcome, $result.Reason, $result.Verified = 'Verified', 'verified', $wantIds }
                    else { $failure = $reasonNow }
                }
                if ($result.MaintenanceSet) {
                    try { $result.MaintenanceCleared = [bool](Clear-NinjaDeviceMaintenance -Session $NinjaSession -DeviceId $id -Confirm:$false) }
                    catch { $result.MaintenanceCleared = $false; $result.Detail = (($result.Detail + ' maintenance not cancelled').Trim()) }
                }
                if ($failure) {
                    $result.Outcome, $result.Reason = 'PatchFailed', $failure
                    if (-not $openRead) { foreach ($t in @(Get-ConnectWiseTicket -Session $ConnectWiseSession -OpenOnly)) { $open.Add($t) }; $openRead = $true }
                    $marker = '[{0} {1}]' -f $policy.ticket.marker, $id
                    $existing = @($open | Where-Object { ([string](Get-MspProperty -InputObject $_ -Name 'summary' -Default '')).StartsWith($marker, [System.StringComparison]::Ordinal) }) | Select-Object -First 1
                    $text = "NinjaOne $word patch run on $($result.Device) (tier $tier) did not finish: $failure after $($result.Checks) check(s). Installable: $(@($installable | ForEach-Object { $_.Name }) -join '; '). Still listed as pending: $(@($pending | ForEach-Object { $_.Id }) -join ', ')."
                    if ($existing) {
                        $null = Add-ConnectWiseTicketNote -Session $ConnectWiseSession -TicketId ([int]$existing.id) -Text $text -Internal -Confirm:$false
                        $result.TicketId, $result.TicketAction = [int]$existing.id, 'Updated'
                    }
                    else {
                        $company = Get-MspProperty -InputObject $policy.ticket.companies -Name $org -Default $policy.ticket.defaultCompany
                        $summary = "$marker Patch install failed on $($result.Device)"
                        if ($summary.Length -gt 100) { $summary = $summary.Substring(0, 100).TrimEnd() }
                        $created = New-ConnectWiseTicket -Session $ConnectWiseSession -Summary $summary -CompanyId ([int]$company.id) -PriorityId ([int]$policy.ticket.priorityId) -InitialDescription $text -Confirm:$false
                        if ($created) { $open.Add($created); $result.TicketId, $result.TicketAction = [int]$created.id, 'Created' }
                    }
                }
            }
        }
        $logResult = switch ($result.Outcome) { 'Verified' { 'success' } 'PatchFailed' { 'failure' } 'Refused' { 'refused' } 'WhatIf' { $null } default { 'skipped' } }
        if ($logResult) {
            Write-MspRunLog -Path $RunLog -RunId $runId -FunctionName 'Invoke-MspPatchOrchestration' -Kind patch -Target $result.Device -Action 'patch-device' -Result $logResult -Reason $result.Reason -Ticket ($result.TicketAction -ne 'None')
        }
        [pscustomobject]$result
    }
}
