function Get-MspAutomationReport {
    <#
    .SYNOPSIS
        Reads the run log and reports automation success and failure, how many alerts were auto-resolved against how many went to a ticket (the ticket reduction), the failed attempts and their reasons, an ESTIMATE of
        technician minutes saved, and whether the service level targets are met.
    .DESCRIPTION
        The log is the JSON lines file the remediation, patch, onboarding, offboarding, inventory and rollback functions write with -RunLog (Write-MspRunLog documents the record). A line that is not a record of
        that shape is counted in SkippedLines and ignored. Definitions, all whole numbers rounded down:
          Attempt            a record whose result is success or failure (an automatic action was tried). skipped, refused, ticketed and unchanged records are decisions, not attempts.
          SuccessRate        successes over attempts.
          Alerts             among the alert records, AutoResolved is the successes and Ticketed is the ones that ended in a ticket (ticketed, failure, unchanged); TicketReductionPercent is
                             AutoResolved over both.
          MinutesSavedEstimate  the minutes in data/time_saved.json for each successful record's action, added up. That table is an ASSUMPTION a person wrote, never a measurement, and the report says so.
          SLO                data/slo.json: successRateTarget, rollbackSuccessTarget and autoResolveTarget. A target is judged only when there is enough data (minAttempts attempts for the success rate,
                             alerts handled for the auto resolve target, at least one rollback attempt for the rollback target); otherwise its status is NoData, never Met.
        -PrometheusPath also writes the counts in the Prometheus text format (names msp_automation_...), the way app/obs.py writes the hub's own counters.
    .PARAMETER LogPath
        The run log file.
    .PARAMETER SloPath
        A service level file other than the module's own.
    .PARAMETER TimeSavedPath
        A minutes-per-action file other than the module's own.
    .PARAMETER Since
        Only records at or after this time.
    .PARAMETER Until
        Only records before this time.
    .PARAMETER PrometheusPath
        Also write the counts to this file in the Prometheus text format.
    .PARAMETER AsText
        Return the report as plain text lines instead of an object.
    .EXAMPLE
        Get-MspAutomationReport -LogPath ./run-log.jsonl -AsText
    .OUTPUTS
        One report object (or its text): Records, SkippedLines, From, To, Attempts, Successes, Failures, SuccessRatePercent, ByKind, Alerts, FailedAttempts, FailureReasons, Rollbacks, MinutesSavedEstimate,
        MinutesSavedBasis, UnpricedActions and Slo.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject], [string])]
    param(
        [Parameter(Mandatory)][string]$LogPath,
        [string]$SloPath,
        [string]$TimeSavedPath,
        [datetimeoffset]$Since,
        [datetimeoffset]$Until,
        [string]$PrometheusPath,
        [switch]$AsText
    )
    $slo = if ($SloPath) { Get-MspDataFile -Name slo -Path $SloPath } else { Get-MspDataFile -Name slo }
    $saved = if ($TimeSavedPath) { Get-MspDataFile -Name timesaved -Path $TimeSavedPath } else { Get-MspDataFile -Name timesaved }
    if (-not (Test-Path -LiteralPath $LogPath)) { throw [System.IO.FileNotFoundException]::new('The run log does not exist.') }
    $kinds = 'alert', 'patch', 'onboarding', 'offboarding', 'inventory', 'rollback'
    $results = 'success', 'failure', 'ticketed', 'unchanged', 'skipped', 'refused'
    $records = [System.Collections.Generic.List[object]]::new()
    $skippedLines = 0
    foreach ($line in [System.IO.File]::ReadAllLines($LogPath, [System.Text.Encoding]::UTF8)) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        try { $r = ConvertFrom-Json -InputObject $line -ErrorAction Stop } catch { $skippedLines++; continue }
        $at = [datetimeoffset]::MinValue
        if ($r -isnot [pscustomobject] -or [string](Get-MspProperty -InputObject $r -Name 'kind' -Default '') -notin $kinds -or [string](Get-MspProperty -InputObject $r -Name 'result' -Default '') -notin $results -or
            -not [datetimeoffset]::TryParse([string](Get-MspProperty -InputObject $r -Name 'ts' -Default ''), [cultureinfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::AssumeUniversal, [ref]$at)) { $skippedLines++; continue }
        if ($PSBoundParameters.ContainsKey('Since') -and $at -lt $Since) { continue }
        if ($PSBoundParameters.ContainsKey('Until') -and $at -ge $Until) { continue }
        $records.Add([pscustomobject]@{ At = $at; Kind = [string]$r.kind; Result = [string]$r.result; Target = [string](Get-MspProperty -InputObject $r -Name 'target' -Default ''); Action = [string](Get-MspProperty -InputObject $r -Name 'action' -Default '')
                Reason = [string](Get-MspProperty -InputObject $r -Name 'reason' -Default '') })
    }
    function Get-Percent {
        param([int]$Part, [int]$Whole)
        if ($Whole -eq 0) { $null } else { [int][math]::Floor(100 * $Part / $Whole) }
    }

    $all = @($records)
    $attempts = @($all | Where-Object { $_.Result -in 'success', 'failure' })
    $successes = @($attempts | Where-Object Result -EQ 'success')
    $failures = @($attempts | Where-Object Result -EQ 'failure')
    $byKind = foreach ($k in $kinds) {
        $of = @($all | Where-Object Kind -EQ $k)
        if ($of.Count -eq 0) { continue }
        [pscustomobject]@{ Kind = $k; Records = $of.Count; Successes = @($of | Where-Object Result -EQ 'success').Count; Failures = @($of | Where-Object Result -EQ 'failure').Count
            Skipped = @($of | Where-Object Result -In 'skipped', 'refused', 'unchanged', 'ticketed').Count }
    }
    $alertRows = @($all | Where-Object Kind -EQ 'alert')
    $auto = @($alertRows | Where-Object Result -EQ 'success').Count
    $ticketed = @($alertRows | Where-Object Result -In 'ticketed', 'failure', 'unchanged').Count
    $rollbacks = @($all | Where-Object Kind -EQ 'rollback')
    $rbOk = @($rollbacks | Where-Object Result -EQ 'success').Count
    $rbAttempts = @($rollbacks | Where-Object Result -In 'success', 'failure').Count

    $minutes = 0
    $unpriced = [System.Collections.Generic.SortedSet[string]]::new([System.StringComparer]::Ordinal)
    foreach ($s in $successes) {
        $row = $saved.minutesPerAction.PSObject.Properties[$s.Action]
        if ($null -eq $row) { $null = $unpriced.Add($s.Action) } else { $minutes += [int]$row.Value }
    }
    $reasons = @{}
    foreach ($f in $failures) { $key = if ($f.Reason) { $f.Reason } else { '(no reason)' }; $reasons[$key] = 1 + [int]$(if ($reasons.ContainsKey($key)) { $reasons[$key] } else { 0 }) }
    $rate = Get-Percent -Part $successes.Count -Whole $attempts.Count
    $reduction = Get-Percent -Part $auto -Whole ($auto + $ticketed)

    function Get-SloLine {
        param($Name, $Target, $Actual, $Enough)
        $status = if (-not $Enough) { 'NoData' } elseif ($Actual -ge $Target) { 'Met' } else { 'NotMet' }
        [pscustomobject]@{ Name = $Name; Target = $Target; Actual = $Actual; Status = $status }
    }
    $sloLines = @(
        Get-SloLine -Name 'success-rate' -Target ([int]$slo.successRateTarget) -Actual $rate -Enough ($attempts.Count -ge [int]$slo.minAttempts)
        Get-SloLine -Name 'rollback-success' -Target ([int]$slo.rollbackSuccessTarget) -Actual (Get-Percent -Part $rbOk -Whole $rbAttempts) -Enough ($rbAttempts -ge 1)
        Get-SloLine -Name 'auto-resolve' -Target ([int]$slo.autoResolveTarget) -Actual $reduction -Enough (($auto + $ticketed) -ge [int]$slo.minAttempts)
    )
    $report = [pscustomobject]@{
        PSTypeName = 'MspAutomation.Report'; Records = $all.Count; SkippedLines = $skippedLines
        From = $(if ($all.Count) { ($all | Sort-Object At | Select-Object -First 1).At } else { $null }); To = $(if ($all.Count) { ($all | Sort-Object At | Select-Object -Last 1).At } else { $null })
        Attempts = $attempts.Count; Successes = $successes.Count; Failures = $failures.Count; SuccessRatePercent = $rate; ByKind = @($byKind)
        Alerts = [pscustomobject]@{ AutoResolved = $auto; Ticketed = $ticketed; TicketReductionPercent = $reduction }
        FailedAttempts = @($failures | ForEach-Object { [pscustomobject]@{ At = $_.At; Kind = $_.Kind; Target = $_.Target; Action = $_.Action; Reason = $_.Reason } })
        FailureReasons = @($reasons.GetEnumerator() | Sort-Object @{ Expression = { $_.Value }; Descending = $true }, Name | ForEach-Object { [pscustomobject]@{ Reason = $_.Name; Count = $_.Value } })
        Rollbacks = [pscustomobject]@{ Attempts = $rbAttempts; Successes = $rbOk; SuccessRatePercent = (Get-Percent -Part $rbOk -Whole $rbAttempts) }
        MinutesSavedEstimate = $minutes; MinutesSavedBasis = [string]$saved.assumption; UnpricedActions = @($unpriced)
        Slo = $sloLines
    }
    if ($PrometheusPath) {
        $lines = [System.Collections.Generic.List[string]]::new()
        $lines.Add('# HELP msp_automation_attempts_total Automation attempts and decisions by kind and result.')
        $lines.Add('# TYPE msp_automation_attempts_total counter')
        foreach ($k in $kinds) {
            foreach ($res in $results) {
                $n = @($all | Where-Object { $_.Kind -eq $k -and $_.Result -eq $res }).Count
                if ($n -gt 0) { $lines.Add("msp_automation_attempts_total{kind=`"$k`",result=`"$res`"} $n") }
            }
        }
        $lines.Add('# HELP msp_automation_success_rate_percent Successes over attempts, whole percent (absent with no attempts).')
        $lines.Add('# TYPE msp_automation_success_rate_percent gauge')
        if ($null -ne $rate) { $lines.Add("msp_automation_success_rate_percent $rate") }
        $lines.Add('# HELP msp_automation_alerts_total Alerts by how they ended.')
        $lines.Add('# TYPE msp_automation_alerts_total counter')
        $lines.Add("msp_automation_alerts_total{outcome=`"auto_resolved`"} $auto")
        $lines.Add("msp_automation_alerts_total{outcome=`"ticketed`"} $ticketed")
        $lines.Add('# HELP msp_automation_ticket_reduction_percent Alerts auto-resolved over alerts handled, whole percent (absent with no alerts).')
        $lines.Add('# TYPE msp_automation_ticket_reduction_percent gauge')
        if ($null -ne $reduction) { $lines.Add("msp_automation_ticket_reduction_percent $reduction") }
        $lines.Add('# HELP msp_automation_minutes_saved_estimate Estimated technician minutes saved. An assumption from time_saved.json, not a measurement.')
        $lines.Add('# TYPE msp_automation_minutes_saved_estimate gauge')
        $lines.Add("msp_automation_minutes_saved_estimate $minutes")
        $lines.Add('# HELP msp_automation_slo_met 1 when the target is met, 0 when it is not; absent with no data.')
        $lines.Add('# TYPE msp_automation_slo_met gauge')
        foreach ($l in $sloLines) { if ($l.Status -ne 'NoData') { $lines.Add("msp_automation_slo_met{slo=`"$($l.Name)`"} $(if ($l.Status -eq 'Met') { 1 } else { 0 })") } }
        [System.IO.File]::WriteAllText($PrometheusPath, (($lines -join "`n") + "`n"), [System.Text.UTF8Encoding]::new($false))
    }
    if (-not $AsText) { return $report }
    $text = [System.Collections.Generic.List[string]]::new()
    $text.Add("Automation report: $($report.Records) record(s), $($report.SkippedLines) unreadable line(s)")
    $text.Add("Attempts $($report.Attempts): $($report.Successes) succeeded, $($report.Failures) failed, success rate $(if ($null -eq $rate) { 'n/a' } else { "$rate%" })")
    $text.Add("Alerts: $auto auto-resolved, $ticketed ticketed, ticket reduction $(if ($null -eq $reduction) { 'n/a' } else { "$reduction%" })")
    foreach ($f in $report.FailureReasons) { $text.Add("Failure reason: $($f.Reason) x$($f.Count)") }
    $text.Add("Technician minutes saved: about $minutes. $($report.MinutesSavedBasis)")
    foreach ($l in $sloLines) { $text.Add("SLO $($l.Name): target $($l.Target)%, actual $(if ($null -eq $l.Actual) { 'n/a' } else { "$($l.Actual)%" }), $($l.Status)") }
    $text -join "`n"
}
