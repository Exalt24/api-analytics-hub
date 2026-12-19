function Get-MspVeeamBackupHealth {
    <#
    .SYNOPSIS
        Reads a Veeam Backup & Replication server's restore points and recent backup job sessions through its REST API and says whether each backup can be restored from today.
    .DESCRIPTION
        Uses only GET requests to the endpoints and query filters the Veeam REST API reference lists (version 1.3-rev3): /api/v1/restorePoints (with isCorruptedFilter and malwareStatusFilter) and /api/v1/sessions
        (typeFilter=BackupJob, resultFilter=Failed and Warning, createdAfterFilter). It changes nothing and starts no restore.
        Action: a restore point flagged corrupted, one flagged Infected or Suspicious, or no restore point newer than MaxAgeHours.
        Review: a backup job session that ended in Failed or Warning inside the look back window.
    .PARAMETER Session
        An object with BaseUrl (the backup server, port 9419) and Token (a SecureString bearer token from the server's /api/oauth2/token), and optionally SkipCertificateCheck for a self signed lab server.
    .PARAMETER MaxAgeHours
        How old the newest restore point may be before it counts as stale. Default 26, a daily job plus a margin.
    .PARAMETER LookBackHours
        How far back job sessions are read. Default 48.
    .PARAMETER Now
        The time the ages are counted from, in UTC. Default is the current time; a test sets it so the result does not depend on the clock.
    .EXAMPLE
        Get-MspVeeamBackupHealth -Session $veeam -MaxAgeHours 26
    .OUTPUTS
        One result: RestorePointsRead, NewestRestorePoint, AgeHours, Corrupted, Flagged (malware status), FailedSessions, WarningSessions, Findings and Verdict (Action, Review or Clear).
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session,
        [ValidateRange(1, 8760)][int]$MaxAgeHours = 26,
        [ValidateRange(1, 8760)][int]$LookBackHours = 48,
        [datetime]$Now = [datetime]::UtcNow
    )
    $points = @(Get-MspVeeamCollection -Session $Session -Path '/api/v1/restorePoints' -Filter 'orderColumn=CreationTime&orderAsc=false')
    $corrupted = @(Get-MspVeeamCollection -Session $Session -Path '/api/v1/restorePoints' -Filter 'isCorruptedFilter=true')
    $flagged = @(Get-MspVeeamCollection -Session $Session -Path '/api/v1/restorePoints' -Filter 'malwareStatusFilter=Infected&malwareStatusFilter=Suspicious')
    $since = $Now.AddHours(-$LookBackHours).ToString("yyyy-MM-dd'T'HH:mm:ss'Z'", [System.Globalization.CultureInfo]::InvariantCulture)
    $failed = @(Get-MspVeeamCollection -Session $Session -Path '/api/v1/sessions' -Filter "typeFilter=BackupJob&resultFilter=Failed&createdAfterFilter=$since")
    $warning = @(Get-MspVeeamCollection -Session $Session -Path '/api/v1/sessions' -Filter "typeFilter=BackupJob&resultFilter=Warning&createdAfterFilter=$since")
    $times = @($points | ForEach-Object { [datetime]::Parse([string](Get-MspProperty -InputObject $_ -Name 'creationTime' -Default ''), [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::AdjustToUniversal) } | Sort-Object -Descending)
    $newest = if ($times.Count -gt 0) { $times[0] } else { $null }
    $age = if ($newest) { [math]::Round(($Now - $newest).TotalHours, 1) } else { $null }
    $findings = [System.Collections.Generic.List[string]]::new()
    $action = $false
    if ($times.Count -eq 0) { $findings.Add('no restore point exists on the server'); $action = $true }
    elseif ($age -gt $MaxAgeHours) { $findings.Add("newest restore point is $age hours old, over the $MaxAgeHours hour limit"); $action = $true }
    if ($corrupted.Count -gt 0) { $findings.Add("$($corrupted.Count) restore point(s) flagged corrupted"); $action = $true }
    if ($flagged.Count -gt 0) { $findings.Add("$($flagged.Count) restore point(s) flagged Infected or Suspicious"); $action = $true }
    if ($failed.Count -gt 0) { $findings.Add("$($failed.Count) backup job session(s) failed in the last $LookBackHours hours") }
    if ($warning.Count -gt 0) { $findings.Add("$($warning.Count) backup job session(s) ended with a warning in the last $LookBackHours hours") }
    [pscustomobject]@{
        PSTypeName         = 'MspAutomation.VeeamBackupHealth'
        RestorePointsRead  = $points.Count
        NewestRestorePoint = $newest
        AgeHours           = $age
        Corrupted          = $corrupted.Count
        Flagged            = $flagged.Count
        FailedSessions     = $failed.Count
        WarningSessions    = $warning.Count
        Findings           = @($findings)
        Verdict            = if ($action) { 'Action' } elseif ($failed.Count -gt 0 -or $warning.Count -gt 0) { 'Review' } else { 'Clear' }
    }
}
