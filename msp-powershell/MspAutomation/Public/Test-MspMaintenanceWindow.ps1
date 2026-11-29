function Test-MspMaintenanceWindow {
    <#
    .SYNOPSIS
        Says whether an instant is inside a tier's maintenance window from the patch policy, whether a blackout covers it, when the window ends, and when the next one starts.
    .DESCRIPTION
        A tier has one or more windows: days of the week, a start and an end time (HH:mm) and a UTC offset in minutes. An end before the start is a window that crosses midnight (it belongs to the day
        it starts on). A blackout (a date range for some tiers or all of them) wins over any window: inside one the answer is never InWindow. NextStart is the first window start after the instant that
        no blackout covers, looked for in the next 60 days, or $null when there is none (or when the instant is already inside a window).
    .PARAMETER Policy
        A patch policy object (Get-MspDataFile -Name patch, or the file's content).
    .PARAMETER Tier
        The tier name.
    .PARAMETER At
        The instant to judge.
    .EXAMPLE
        Test-MspMaintenanceWindow -Policy $policy -Tier gold -At ([datetimeoffset]'2026-12-01T03:30:00Z')
    .OUTPUTS
        An object with Tier, At, InWindow, Blackout (the reason, or $null), WindowEnd and NextStart.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Policy,
        [Parameter(Mandatory)][string]$Tier,
        [Parameter(Mandatory)][datetimeoffset]$At
    )
    $tierRow = $Policy.tiers.PSObject.Properties[$Tier]
    if ($null -eq $tierRow) { throw [System.ArgumentException]::new("The patch policy has no tier '$Tier'.") }
    $blackout = Get-MspBlackout -Policy $Policy -Tier $Tier -At $At
    $inWindow = $false
    $windowEnd = $null
    if (-not $blackout) {
        foreach ($w in @($tierRow.Value.windows)) {
            $offset = [timespan]::FromMinutes([int]$w.utcOffsetMinutes)
            $local = $At.ToOffset($offset)
            $start = [timespan]::Parse($w.start)
            $end = [timespan]::Parse($w.end)
            $today = $local.DateTime.Date
            $todayName = $local.DayOfWeek.ToString().Substring(0, 3)
            $yesterdayName = $local.DateTime.AddDays(-1).DayOfWeek.ToString().Substring(0, 3)
            $tod = $local.TimeOfDay
            if ($start -lt $end) {
                if (@($w.days) -contains $todayName -and $tod -ge $start -and $tod -lt $end) { $inWindow = $true; $windowEnd = [datetimeoffset]::new($today.Add($end), $offset) }
            }
            else {
                if (@($w.days) -contains $todayName -and $tod -ge $start) { $inWindow = $true; $windowEnd = [datetimeoffset]::new($today.AddDays(1).Add($end), $offset) }
                elseif (@($w.days) -contains $yesterdayName -and $tod -lt $end) { $inWindow = $true; $windowEnd = [datetimeoffset]::new($today.Add($end), $offset) }
            }
            if ($inWindow) { break }
        }
    }
    $next = $null
    if (-not $inWindow) {
        foreach ($w in @($tierRow.Value.windows)) {
            $offset = [timespan]::FromMinutes([int]$w.utcOffsetMinutes)
            $start = [timespan]::Parse($w.start)
            $baseDay = $At.ToOffset($offset).DateTime.Date
            for ($d = -1; $d -le 60; $d++) {
                $day = $baseDay.AddDays($d)
                if (@($w.days) -notcontains $day.DayOfWeek.ToString().Substring(0, 3)) { continue }
                $candidate = [datetimeoffset]::new($day.Add($start), $offset)
                if ($candidate -le $At) { continue }
                if (Get-MspBlackout -Policy $Policy -Tier $Tier -At $candidate) { continue }
                if ($null -eq $next -or $candidate -lt $next) { $next = $candidate }
                break
            }
        }
    }
    [pscustomobject]@{ PSTypeName = 'MspAutomation.WindowCheck'; Tier = $Tier; At = $At; InWindow = $inWindow; Blackout = $blackout; WindowEnd = $windowEnd; NextStart = $next }
}
