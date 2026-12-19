function Get-MspRetentionLabel {
    <#
    .SYNOPSIS
        Reads a tenant's Microsoft Purview retention labels through Microsoft Graph and reports the ones that deserve a second look before a records or compliance review.
    .DESCRIPTION
        Reads GET /security/labels/retentionLabels (every page; the retentionLabel resource in the Graph security API) and judges each label from what Microsoft documents on it:
        behaviorDuringRetentionPeriod (doNotRetain, retain, retainAsRecord, retainAsRegulatoryRecord), actionAfterRetentionPeriod (none, delete, startDispositionReview, relabel),
        retentionTrigger, retentionDuration (a number of days or forever) and isInUse. It changes nothing.
        Review: a label that deletes content after a retention period under 365 days, a label that deletes content and keeps it for no period at all, and a label that holds forever with a delete action (a contradiction).
        Info: a regulatory record label (it cannot be removed or edited once applied) and a label no policy uses.
    .PARAMETER Session
        A session from Connect-MspGraph. The app needs the RecordsManagement.Read.All permission.
    .EXAMPLE
        Get-MspRetentionLabel -Session $graph
    .OUTPUTS
        One result: LabelsRead, Verdict (Review when any label is Review, otherwise Clear), Labels (every label judged: Id, DisplayName, Behavior, ActionAfter, Trigger, Days, Forever, InUse, Risk, Findings) and Review (the Review ones).
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session
    )
    $labels = @(Get-MspGraphCollection -Session $Session -Path '/security/labels/retentionLabels')
    $judged = foreach ($label in $labels) {
        $behavior = [string](Get-MspProperty -InputObject $label -Name 'behaviorDuringRetentionPeriod' -Default 'doNotRetain')
        $action = [string](Get-MspProperty -InputObject $label -Name 'actionAfterRetentionPeriod' -Default 'none')
        $duration = Get-MspProperty -InputObject $label -Name 'retentionDuration' -Default $null
        $daysValue = Get-MspProperty -InputObject $duration -Name 'days' -Default $null
        $type = [string](Get-MspProperty -InputObject $duration -Name '@odata.type' -Default '')
        $forever = $type -like '*Forever'
        $days = if ($null -ne $daysValue) { [int]$daysValue } else { $null }
        $inUse = [bool](Get-MspProperty -InputObject $label -Name 'isInUse' -Default $false)
        $findings = [System.Collections.Generic.List[string]]::new()
        $risk = 'None'
        if ($action -eq 'delete' -and $null -ne $days -and $days -gt 0 -and $days -lt 365) {
            $findings.Add("deletes content after $days days, under a year")
            $risk = 'Review'
        }
        if ($action -eq 'delete' -and $behavior -eq 'doNotRetain') {
            $findings.Add('deletes content with no retention period at all')
            $risk = 'Review'
        }
        if ($action -eq 'delete' -and $forever) {
            $findings.Add('holds content forever and also deletes it afterwards')
            $risk = 'Review'
        }
        if ($behavior -eq 'retainAsRegulatoryRecord') { $findings.Add('regulatory record: it cannot be edited or removed once applied') }
        if (-not $inUse) { $findings.Add('not used by any label policy') }
        [pscustomobject]@{
            Id          = [string](Get-MspProperty -InputObject $label -Name 'id' -Default '')
            DisplayName = [string](Get-MspProperty -InputObject $label -Name 'displayName' -Default '')
            Behavior    = $behavior
            ActionAfter = $action
            Trigger     = [string](Get-MspProperty -InputObject $label -Name 'retentionTrigger' -Default '')
            Days        = $days
            Forever     = $forever
            InUse       = $inUse
            Risk        = $risk
            Findings    = @($findings)
        }
    }
    $judged = @($judged)
    $review = @($judged | Where-Object Risk -EQ 'Review')
    [pscustomobject]@{
        PSTypeName = 'MspAutomation.RetentionLabelReport'
        LabelsRead = $labels.Count
        Verdict    = if ($review.Count -gt 0) { 'Review' } else { 'Clear' }
        Labels     = $judged
        Review     = $review
    }
}
