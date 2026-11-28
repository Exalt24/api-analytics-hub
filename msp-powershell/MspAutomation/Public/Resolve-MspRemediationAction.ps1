function Resolve-MspRemediationAction {
    <#
    .SYNOPSIS
        Decides, from the rules table alone, whether an alert gets an automatic action or goes to a person. It runs nothing and calls nothing.
    .DESCRIPTION
        The FIRST rule whose sourceType matches (and, when the rule has textAnyOf, whose phrases appear in the alert's sourceName and subject) decides; later rules are never tried. The
        rule is then refused, and the alert becomes a ticket, when any of these holds, checked in this order:
          no-rule                  no rule matched
          high-risk                the rule's risk is not low (a reboot is never automatic)
          device-offline           the alert's device is offline, so nothing could run on it
          node-class               the device's nodeClass is not one of the rule's nodeClasses, or is missing
          service-not-allowlisted  the rule restarts a service named in the subject's first pair of single quotes, and that name is not in the rule's allowlist (case ignored)
        An allowlisted service comes back with the allowlist's own spelling.
    .PARAMETER Alert
        An alert object from Get-NinjaAlert.
    .PARAMETER Rules
        A rule set from the module's remediation rules file. When omitted the module's own data/remediation_rules.json is loaded.
    .EXAMPLE
        Get-NinjaAlert -Session $session | Resolve-MspRemediationAction | Group-Object Decision, Reason
    .OUTPUTS
        An object with Decision (Run or Ticket), RuleId, Action, Reason, Service and Risk.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory, ValueFromPipeline)][pscustomobject]$Alert,
        [pscustomobject]$Rules
    )
    begin {
        if (-not $Rules) { $Rules = Get-MspRuleSet -Name remediation }
    }
    process {
        $sourceType = [string](Get-MspProperty -InputObject $Alert -Name 'sourceType' -Default '')
        $text = Get-MspWordList -Text ((Get-MspProperty -InputObject $Alert -Name 'sourceName' -Default '') + ' ' + (Get-MspProperty -InputObject $Alert -Name 'subject' -Default ''))
        $matched = $null
        foreach ($rule in @($Rules.rules)) {
            if ($sourceType -notin @($rule.sourceTypes)) { continue }
            $phrases = @(Get-MspProperty -InputObject $rule -Name 'textAnyOf' -Default @())
            if ($phrases.Count -gt 0 -and -not ($phrases | Where-Object { Test-MspPhrase -TextWords $text -Phrase $_ })) { continue }
            $matched = $rule
            break
        }
        $refuse = {
            param([string]$Reason)
            [pscustomobject]@{
                PSTypeName = 'MspAutomation.RemediationDecision'
                Decision   = 'Ticket'
                RuleId     = if ($matched) { $matched.id } else { $null }
                Action     = if ($matched) { $matched.action } else { $null }
                Reason     = $Reason
                Service    = $null
                Risk       = if ($matched) { $matched.risk } else { $null }
            }
        }
        if (-not $matched) { & $refuse 'no-rule'; return }
        if ($matched.risk -ne 'low') { & $refuse 'high-risk'; return }
        $device = Get-MspProperty -InputObject $Alert -Name 'device' -Default $null
        if ([bool](Get-MspProperty -InputObject $device -Name 'offline' -Default $false)) { & $refuse 'device-offline'; return }
        $nodeClass = [string](Get-MspProperty -InputObject $device -Name 'nodeClass' -Default '')
        if (-not $nodeClass -or $nodeClass -notin @($matched.nodeClasses)) { & $refuse 'node-class'; return }
        $service = $null
        if ([bool](Get-MspProperty -InputObject $matched -Name 'serviceFromQuotes' -Default $false)) {
            $subject = [string](Get-MspProperty -InputObject $Alert -Name 'subject' -Default '')
            $first = $subject.IndexOf("'")
            $second = if ($first -ge 0) { $subject.IndexOf("'", $first + 1) } else { -1 }
            $named = if ($second -gt $first) { $subject.Substring($first + 1, $second - $first - 1) } else { '' }
            $service = @($matched.serviceAllowlist) | Where-Object { $_ -ieq $named } | Select-Object -First 1
            if (-not $named -or -not $service) { & $refuse 'service-not-allowlisted'; return }
        }
        [pscustomobject]@{
            PSTypeName = 'MspAutomation.RemediationDecision'
            Decision   = 'Run'
            RuleId     = $matched.id
            Action     = $matched.action
            Reason     = 'rule-matched'
            Service    = $service
            Risk       = $matched.risk
        }
    }
}
