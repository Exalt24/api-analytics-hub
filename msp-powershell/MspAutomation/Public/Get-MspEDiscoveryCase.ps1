function Get-MspEDiscoveryCase {
    <#
    .SYNOPSIS
        Reads a tenant's Microsoft Purview eDiscovery cases through Microsoft Graph, with each case's legal holds and custodians, and reports the cases whose holds do not match their state.
    .DESCRIPTION
        Reads GET /security/cases/ediscoveryCases (every page), then for each case GET .../legalHolds and GET .../custodians (the eDiscovery case, legalHold and custodian resources in the Graph security API), and judges each case:
        High: a legal hold whose status is error, because it is not preserving what it was set to preserve.
        Review: an active case with no legal hold (the content can still be deleted), an active case whose holds are all switched off, and a closed case that still has an enabled hold (it keeps content nobody is reviewing).
        It changes nothing. Cases that are pendingDelete are read and reported with no finding.
    .PARAMETER Session
        A session from Connect-MspGraph. The app needs the eDiscovery.Read.All permission.
    .EXAMPLE
        Get-MspEDiscoveryCase -Session $graph
    .OUTPUTS
        One result: CasesRead, Verdict (Action when any case is High, Review when the worst is Review, otherwise Clear), Cases (every case judged: Id, DisplayName, Status, Holds, EnabledHolds, Custodians, Risk, Findings) and Flagged (the High and Review ones).
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][pscustomobject]$Session
    )
    $cases = @(Get-MspGraphCollection -Session $Session -Path '/security/cases/ediscoveryCases')
    $judged = foreach ($case in $cases) {
        $id = [string](Get-MspProperty -InputObject $case -Name 'id' -Default '')
        $status = [string](Get-MspProperty -InputObject $case -Name 'status' -Default 'unknown')
        $key = [uri]::EscapeDataString($id)
        $holds = @(Get-MspGraphCollection -Session $Session -Path "/security/cases/ediscoveryCases/$key/legalHolds")
        $custodians = @(Get-MspGraphCollection -Session $Session -Path "/security/cases/ediscoveryCases/$key/custodians")
        $enabled = @($holds | Where-Object { [bool](Get-MspProperty -InputObject $_ -Name 'isEnabled' -Default $false) })
        $errored = @($holds | Where-Object { [string](Get-MspProperty -InputObject $_ -Name 'status' -Default '') -eq 'error' })
        $findings = [System.Collections.Generic.List[string]]::new()
        $risk = 'None'
        if ($errored.Count -gt 0) {
            $findings.Add("$($errored.Count) legal hold in error, not preserving content")
            $risk = 'High'
        }
        if ($status -eq 'active') {
            if ($holds.Count -eq 0) { $findings.Add('active case with no legal hold'); if ($risk -ne 'High') { $risk = 'Review' } }
            elseif ($enabled.Count -eq 0) { $findings.Add('active case whose legal holds are all switched off'); if ($risk -ne 'High') { $risk = 'Review' } }
        }
        if ($status -in @('closed', 'closedWithError') -and $enabled.Count -gt 0) {
            $findings.Add('closed case that still has an enabled legal hold')
            if ($risk -ne 'High') { $risk = 'Review' }
        }
        [pscustomobject]@{
            Id           = $id
            DisplayName  = [string](Get-MspProperty -InputObject $case -Name 'displayName' -Default '')
            Status       = $status
            Holds        = $holds.Count
            EnabledHolds = $enabled.Count
            Custodians   = $custodians.Count
            Risk         = $risk
            Findings     = @($findings)
        }
    }
    $judged = @($judged)
    $flagged = @($judged | Where-Object { $_.Risk -in @('High', 'Review') })
    $verdict = if (@($judged | Where-Object Risk -EQ 'High').Count -gt 0) { 'Action' } elseif ($flagged.Count -gt 0) { 'Review' } else { 'Clear' }
    [pscustomobject]@{
        PSTypeName = 'MspAutomation.EDiscoveryCaseReport'
        CasesRead  = $cases.Count
        Verdict    = $verdict
        Cases      = $judged
        Flagged    = $flagged
    }
}
