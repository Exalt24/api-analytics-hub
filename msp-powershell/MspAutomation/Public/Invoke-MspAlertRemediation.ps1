function Invoke-MspAlertRemediation {
    <#
    .SYNOPSIS
        The alert remediation runbook: for each active NinjaOne alert it decides an action from the rules table, runs it through an injected executor, checks that the alert cleared, and opens
        or updates a ConnectWise ticket when it did not.
    .DESCRIPTION
        For each alert, in the order NinjaOne lists them:
          1. Resolve-MspRemediationAction decides Run or Ticket from data/remediation_rules.json.
          2. A Run for an alert that already has an OPEN ticket (its summary starts with the marker "[NJ <first 8 characters of the alert uid>]") becomes a Ticket with the reason
             already-ticketed, so one alert gets at most one automatic attempt however often the runbook is scheduled.
          3. After maxActionsPerRun automatic actions in one run (or -MaxActions), every further Run becomes a Ticket with the reason action-budget.
          4. A Run calls the executor, then re-reads the alert list up to verifyAttempts times (waiting verifyDelaySeconds before each): the alert is fixed only if its uid is no longer in the
             list. What the executor reported, or whether it threw, never counts as success. A fixed alert opens no ticket: that is the ticket reduction.
          5. An alert that is not fixed, or was never given an action, gets a ticket with a priority from its severity (one level higher after a failed attempt) and a note saying what happened;
             if an open ticket exists already, its priority is raised only when the new priority is more urgent, with a note, and otherwise nothing is written.
        -WhatIf runs nothing, writes nothing and reads only: the decisions come back with the outcome WhatIf.

        The executor is a script block called as:  & $Executor -Action <name> -Alert <alert> -Service <name or $null>  and may return an object with Succeeded and Detail. The real one is
        Invoke-MspWindowsAction (Windows only); the tests pass a fake.
    .PARAMETER NinjaSession
        A session from Connect-NinjaOne.
    .PARAMETER ConnectWiseSession
        A session from Connect-ConnectWise.
    .PARAMETER Executor
        The script block that performs an action.
    .PARAMETER Alert
        Alerts to work on (from the pipeline or a variable). When omitted, every active alert is read.
    .PARAMETER MaxActions
        The most automatic actions in this run. Defaults to maxActionsPerRun in the rules file.
    .PARAMETER RulesPath
        A remediation rules file other than the module's own.
    .PARAMETER RunLog
        A run log file to append one record per alert to (Get-MspAutomationReport reads it). Nothing is written under -WhatIf.
    .EXAMPLE
        $exec = { param($Action, $Alert, $Service) Invoke-MspWindowsAction -Action $Action -Service $Service -ComputerName $Alert.device.dnsName -Confirm:$false }
        Invoke-MspAlertRemediation -NinjaSession $ninja -ConnectWiseSession $cw -Executor $exec -WhatIf
    .OUTPUTS
        One result per alert: Uid, Device, SourceType, Severity, RuleId, Action, Decision, Reason, Outcome, Level, TicketId, Verified, Checks and Detail.
        Outcome is Remediated, RemediationFailed, Ticketed, TicketRaised, Unchanged or WhatIf.
    #>
    [CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$NinjaSession,
        [Parameter(Mandatory)][pscustomobject]$ConnectWiseSession,
        [Parameter(Mandatory)][scriptblock]$Executor,
        [Parameter(ValueFromPipeline)][pscustomobject[]]$Alert,
        [ValidateRange(0, 1000)][int]$MaxActions,
        [string]$RulesPath,
        [string]$RunLog
    )
    begin {
        $runId = [guid]::NewGuid().ToString('N').Substring(0, 12)
        $rules = if ($RulesPath) { Get-MspRuleSet -Name remediation -Path $RulesPath } else { Get-MspRuleSet -Name remediation }
        $budget = if ($PSBoundParameters.ContainsKey('MaxActions')) { $MaxActions } else { [int]$rules.maxActionsPerRun }
        $given = [System.Collections.Generic.List[object]]::new()
    }
    process {
        foreach ($item in @($Alert)) { if ($null -ne $item) { $given.Add($item) } }
    }
    end {
        $alerts = if ($PSBoundParameters.ContainsKey('Alert')) { @($given) } else { @(Get-NinjaAlert -Session $NinjaSession) }
        $open = [System.Collections.Generic.List[object]]::new()
        foreach ($t in @(Get-ConnectWiseTicket -Session $ConnectWiseSession -OpenOnly)) { $open.Add($t) }
        $ran = 0
        foreach ($item in $alerts) {
            $uid = [string](Get-MspProperty -InputObject $item -Name 'uid' -Default '')
            $device = Get-MspProperty -InputObject $item -Name 'device' -Default $null
            $deviceName = [string](Get-MspProperty -InputObject $device -Name 'displayName' -Default ('device ' + [string](Get-MspProperty -InputObject $item -Name 'deviceId' -Default '?')))
            $severity = [string](Get-MspProperty -InputObject $item -Name 'severity' -Default '')
            $sourceType = [string](Get-MspProperty -InputObject $item -Name 'sourceType' -Default '')
            $marker = Get-MspAlertMarker -Uid $uid
            $existing = @($open | Where-Object { ([string](Get-MspProperty -InputObject $_ -Name 'summary' -Default '')).StartsWith($marker, [System.StringComparison]::Ordinal) }) | Select-Object -First 1

            $decision = Resolve-MspRemediationAction -Alert $item -Rules $rules
            $reason = $decision.Reason
            $runIt = $decision.Decision -eq 'Run'
            if ($runIt -and $existing) { $runIt = $false; $reason = 'already-ticketed' }
            if ($runIt -and $ran -ge $budget) { $runIt = $false; $reason = 'action-budget' }

            $outcome = $null
            $verified = $false
            $checks = 0
            $detail = ''
            $failed = $false
            if ($runIt) {
                if ($PSCmdlet.ShouldProcess("alert $marker on $deviceName", "run $($decision.Action)")) {
                    $ran++
                    try {
                        $reply = & $Executor -Action $decision.Action -Alert $item -Service $decision.Service
                        $detail = [string](Get-MspProperty -InputObject (@($reply) | Select-Object -Last 1) -Name 'Detail' -Default '')
                    }
                    catch {
                        $detail = 'the executor threw: ' + $_.Exception.GetType().Name
                    }
                    for ($i = 1; $i -le [int]$rules.verifyAttempts; $i++) {
                        Wait-MspInterval -Seconds ([double]$rules.verifyDelaySeconds)
                        $checks = $i
                        if (@(Get-NinjaAlert -Session $NinjaSession -Uid $uid).Count -eq 0) { $verified = $true; break }
                    }
                    if ($verified) { $outcome = 'Remediated' } else { $outcome = 'RemediationFailed'; $failed = $true }
                }
                else {
                    $outcome = 'WhatIf'
                }
            }
            $level = Get-MspSeverityLevel -Rules $rules -Severity $severity -AttemptFailed:$failed
            $ticketId = $null
            if ($outcome -ne 'Remediated' -and $outcome -ne 'WhatIf') {
                $text = Get-MspTicketNote -Item $item -Marker $marker -Decision $decision -Reason $reason -Failed $failed -Checks $checks -Detail $detail -DeviceName $deviceName
                if ($existing) {
                    $ticketId = [int]$existing.id
                    $current = Get-MspLevelOfPriority -Rules $rules -Priority (Get-MspProperty -InputObject $existing -Name 'priority' -Default $null)
                    if ($level -lt $current) {
                        $raised = Update-ConnectWiseTicket -Session $ConnectWiseSession -Id $ticketId -PriorityId (Get-MspPriorityId -Rules $rules -Level $level)
                        $null = Add-ConnectWiseTicketNote -Session $ConnectWiseSession -TicketId $ticketId -Text $text -Internal
                        if ($raised) { $existing.priority = $raised.priority; $outcome = 'TicketRaised' } else { $outcome = 'WhatIf' }
                    }
                    else { $outcome = 'Unchanged' }
                }
                else {
                    $org = [string](Get-MspProperty -InputObject $device -Name 'organizationId' -Default '')
                    $company = Get-MspProperty -InputObject $rules.companies -Name $org -Default $rules.defaultCompany
                    $summary = ("$marker $((Get-MspProperty -InputObject $item -Name 'subject' -Default (Get-MspProperty -InputObject $item -Name 'sourceName' -Default 'NinjaOne alert'))) on $deviceName")
                    if ($summary.Length -gt 100) { $summary = $summary.Substring(0, 100).TrimEnd() }
                    $created = New-ConnectWiseTicket -Session $ConnectWiseSession -Summary $summary -CompanyId ([int]$company.id) -PriorityId (Get-MspPriorityId -Rules $rules -Level $level) -InitialDescription $text
                    if ($created) {
                        $ticketId = [int]$created.id
                        $open.Add($created)
                        $outcome = if ($failed) { 'RemediationFailed' } else { 'Ticketed' }
                    }
                    else { $outcome = 'WhatIf' }
                }
            }
            $row = [pscustomobject]@{
                PSTypeName = 'MspAutomation.RemediationResult'
                Uid        = $uid
                Device     = $deviceName
                SourceType = $sourceType
                Severity   = $severity
                RuleId     = $decision.RuleId
                Action     = $decision.Action
                Decision   = if ($runIt) { 'Run' } else { 'Ticket' }
                Reason     = $reason
                Outcome    = $outcome
                Level      = $level
                TicketId   = $ticketId
                Verified   = $verified
                Checks     = $checks
                Detail     = $detail
            }
            $logWord = switch ($outcome) { 'Remediated' { 'success' } 'RemediationFailed' { 'failure' } 'Ticketed' { 'ticketed' } 'TicketRaised' { 'ticketed' } 'Unchanged' { 'unchanged' } default { $null } }
            if ($logWord) {
                Write-MspRunLog -Path $RunLog -RunId $runId -FunctionName 'Invoke-MspAlertRemediation' -Kind alert -Target "$deviceName $marker" -Action $(if ($decision.Action) { [string]$decision.Action } else { 'none' }) `
                    -Result $logWord -Reason $reason -Ticket ($outcome -in 'RemediationFailed', 'Ticketed', 'TicketRaised')
            }
            $row
        }
    }
}
