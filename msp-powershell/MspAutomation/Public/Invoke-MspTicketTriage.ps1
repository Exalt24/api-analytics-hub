function Invoke-MspTicketTriage {
    <#
    .SYNOPSIS
        Classifies a ticket, sets its priority from the text and the client's tier, picks a route, and pulls device names out of the text.
    .DESCRIPTION
        All of it comes from data/triage_rules.json, which the Python oracle in tests/msp_powershell_oracle.py reads too. The words of the summary and description are lower case runs of
        letters and digits; a keyword of several words must appear as those words next to each other.
          Category   the category with the most of its keywords present; a tie goes to the one listed first; none present is the fallback category and NeedsHuman is true.
          Priority   the category's base level, one more urgent for each urgent keyword present (at most urgentMaxSteps), one less urgent for each calm keyword (at most calmMaxSteps), moved by
                     the client tier's shift, held between 1 and the lowest level, then never less urgent than the category's minLevel when it has one.
          Tier       the client's tier from clientTiers (company name, case and spacing ignored), else defaultTier.
          Route      the category's route, or the priority desk for a tier in priorityDeskTiers at priorityDeskMaxLevel or more urgent.
          Devices    names like SRV-042 (2 to 4 letters, a dash, 2 to 4 digits, not part of a longer word), upper case, in order of first appearance.
        With -Apply the ticket's priority (and board, when the rules know the route's id) is patched and a note records the reasons. Supports -WhatIf and -Confirm; without -Apply nothing is written.
    .PARAMETER Ticket
        A ticket object from Get-ConnectWiseTicket (summary, company.name and id are used).
    .PARAMETER Summary
        The summary text, when there is no ticket object.
    .PARAMETER Description
        Extra text to read with the summary: the ticket's first note or the email body.
    .PARAMETER Company
        The client's name, when there is no ticket object.
    .PARAMETER Apply
        Write the result to the ticket. Needs -Ticket and -Session.
    .PARAMETER Session
        A session from Connect-ConnectWise, for -Apply.
    .PARAMETER RulesPath
        A triage rules file other than the module's own.
    .EXAMPLE
        Get-ConnectWiseTicket -Session $cw -OpenOnly | Invoke-MspTicketTriage | Format-Table Category, Priority, Route, Tier
    .OUTPUTS
        An object with TicketId, Category, Priority, PriorityName, PriorityId, Route, BoardId, Tier, NeedsHuman, Keywords, Urgent, Calm, Devices and Reasons.
    #>
    [CmdletBinding(SupportsShouldProcess, DefaultParameterSetName = 'Ticket')]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory, ValueFromPipeline, ParameterSetName = 'Ticket')][pscustomobject]$Ticket,
        [Parameter(Mandatory, ParameterSetName = 'Text')][string]$Summary,
        [Parameter(ParameterSetName = 'Text')][Parameter(ParameterSetName = 'Ticket')][string]$Description,
        [Parameter(ParameterSetName = 'Text')][string]$Company,
        [Parameter(ParameterSetName = 'Ticket')][switch]$Apply,
        [Parameter(ParameterSetName = 'Ticket')][pscustomobject]$Session,
        [string]$RulesPath
    )
    begin {
        $rules = if ($RulesPath) { Get-MspRuleSet -Name triage -Path $RulesPath } else { Get-MspRuleSet -Name triage }
        if ($Apply -and -not $Session) { throw [System.ArgumentException]::new('-Apply needs a -Session.') }
    }
    process {
        $ticketId = $null
        if ($PSCmdlet.ParameterSetName -eq 'Ticket') {
            $summaryText = [string](Get-MspProperty -InputObject $Ticket -Name 'summary' -Default '')
            $companyName = [string](Get-MspProperty -InputObject (Get-MspProperty -InputObject $Ticket -Name 'company' -Default $null) -Name 'name' -Default '')
            $ticketId = Get-MspProperty -InputObject $Ticket -Name 'id' -Default $null
        }
        else {
            $summaryText = $Summary
            $companyName = $Company
        }
        $words = Get-MspWordList -Text ($summaryText + ' ' + $Description)

        $best = $null
        $bestHits = @()
        foreach ($category in @($rules.categories)) {
            $hits = @(@($category.keywords) | Where-Object { Test-MspPhrase -TextWords $words -Phrase $_ })
            if ($hits.Count -gt $bestHits.Count) { $best = $category; $bestHits = $hits }
        }
        $needsHuman = $null -eq $best
        if ($needsHuman) { $best = $rules.fallbackCategory }

        $urgent = @(@($rules.urgentKeywords) | Where-Object { Test-MspPhrase -TextWords $words -Phrase $_ })
        $calm = @(@($rules.calmKeywords) | Where-Object { Test-MspPhrase -TextWords $words -Phrase $_ })
        $lowest = @($rules.priorityLevels).Count
        $level = [int]$best.basePriority
        $level -= [math]::Min($urgent.Count * [int]$rules.urgentStep, [int]$rules.urgentMaxSteps)
        $level += [math]::Min($calm.Count * [int]$rules.calmStep, [int]$rules.calmMaxSteps)

        $key = (($companyName -split '\s+' | Where-Object { $_ }) -join ' ').ToLowerInvariant()
        $tier = [string](Get-MspProperty -InputObject $rules.clientTiers -Name $key -Default $rules.defaultTier)
        $level += [int]$rules.tierShift.PSObject.Properties[$tier].Value
        $level = [math]::Min([math]::Max($level, 1), $lowest)
        $minLevel = Get-MspProperty -InputObject $best -Name 'minLevel' -Default $null
        if ($null -ne $minLevel) { $level = [math]::Min($level, [int]$minLevel) }

        $route = [string]$best.route
        if ($tier -in @($rules.priorityDeskTiers) -and $level -le [int]$rules.priorityDeskMaxLevel) { $route = [string]$rules.priorityDeskRoute }
        $boardId = Get-MspProperty -InputObject $rules.boardIds -Name $route -Default $null

        $devices = [System.Collections.Generic.List[string]]::new()
        foreach ($m in [regex]::Matches($summaryText + ' ' + $Description, '(?<![A-Za-z0-9-])[A-Za-z]{2,4}-[0-9]{2,4}(?![A-Za-z0-9-])')) {
            $name = $m.Value.ToUpperInvariant()
            if (-not $devices.Contains($name)) { $devices.Add($name) }
        }
        $reasons = "category $($best.name)" + $(if ($needsHuman) { ' (no keyword matched, needs a person)' } else { " from: $($bestHits -join ', ')" }) +
            "; tier $tier; priority $level" + $(if ($urgent.Count) { "; urgent: $($urgent -join ', ')" } else { '' })
        $result = [pscustomobject]@{
            PSTypeName   = 'MspAutomation.TriageResult'
            TicketId     = $ticketId
            Category     = [string]$best.name
            Priority     = $level
            PriorityName = [string](@($rules.priorityLevels) | Where-Object { [int]$_.level -eq $level }).name
            PriorityId   = Get-MspPriorityId -Rules $rules -Level $level
            Route        = $route
            BoardId      = $boardId
            Tier         = $tier
            NeedsHuman   = $needsHuman
            Keywords     = @($bestHits)
            Urgent       = @($urgent)
            Calm         = @($calm)
            Devices      = @($devices)
            Reasons      = $reasons
        }
        if ($Apply) {
            if ($null -eq $ticketId) { throw [System.ArgumentException]::new('-Apply needs a ticket with an id.') }
            if ($PSCmdlet.ShouldProcess("ConnectWise ticket $ticketId", "set priority $level and route $route")) {
                if ($null -ne $boardId) { $null = Update-ConnectWiseTicket -Session $Session -Id ([int]$ticketId) -PriorityId $result.PriorityId -BoardId ([int]$boardId) }
                else { $null = Update-ConnectWiseTicket -Session $Session -Id ([int]$ticketId) -PriorityId $result.PriorityId }
                $null = Add-ConnectWiseTicketNote -Session $Session -TicketId ([int]$ticketId) -Text "Auto-triage: $reasons; route $route." -Internal
            }
        }
        $result
    }
}
