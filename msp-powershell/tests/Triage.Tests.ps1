#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# Ticket auto-triage: worked examples (each refusal with a positive control), the -Apply path against the ConnectWise stand-in, and 25 seeded random worlds of 60 tickets
# checked against the Python oracle, which reads the same rules file and shares no code with the module.

BeforeAll {
    . $PSScriptRoot/TestHelpers.ps1
    Import-Module (Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1') -Force
    $script:s = Open-MspStandIn
    $script:rules = Get-Content -LiteralPath (Join-Path $PSScriptRoot '../MspAutomation/data/triage_rules.json') -Raw | ConvertFrom-Json
}

AfterAll { Close-MspStandIn -StandIn $script:s }

Describe 'Invoke-MspTicketTriage examples' {
    It '<name>' -ForEach @(
        @{ name = 'an urgent network outage for a platinum client goes to the priority desk at level 1'; summary = 'VPN down for all users'; company = 'Acme Co'
            category = 'Network'; priority = 1; route = 'Priority Desk'; tier = 'platinum' }
        @{ name = 'a calm hardware request for a bronze client is held at the lowest level'; summary = 'Printer jams sometimes, no rush'; company = 'Corner Bakery'
            category = 'Hardware'; priority = 4; route = 'Field Services'; tier = 'bronze' }
        @{ name = 'a tie between Security and Email goes to the category listed first'; summary = 'Phishing email reported by the CEO'; company = 'Delta Freight'
            category = 'Security'; priority = 2; route = 'Security Desk'; tier = 'silver' }
        @{ name = 'Security is never less urgent than its minimum level, even for a calm bronze question'; summary = 'Quick question about phishing'; company = 'Corner Bakery'
            category = 'Security'; priority = 2; route = 'Security Desk'; tier = 'bronze' }
        @{ name = 'a company name is matched ignoring case and spacing'; summary = 'Printer is out of toner'; company = '  ACME    co '
            category = 'Hardware'; priority = 2; route = 'Priority Desk'; tier = 'platinum' }
    ) {
        $r = Invoke-MspTicketTriage -Summary $summary -Company $company
        $r.Category | Should -Be $category
        $r.Priority | Should -Be $priority
        $r.Route | Should -Be $route
        $r.Tier | Should -Be $tier
        $r.NeedsHuman | Should -BeFalse
    }
    It 'gives a ticket with no keyword the fallback category and marks it for a person' {
        $r = Invoke-MspTicketTriage -Summary 'hello there' -Company 'Birch Dental'
        $r.Category | Should -Be 'General'
        $r.NeedsHuman | Should -BeTrue
        $r.Keywords | Should -HaveCount 0
        $r.Priority | Should -Be 3
    }
    It 'reads a client it does not know as the default tier (control for the name match)' {
        (Invoke-MspTicketTriage -Summary 'Printer is out of toner' -Company 'Acme Co').Tier | Should -Be 'platinum'
        (Invoke-MspTicketTriage -Summary 'Printer is out of toner' -Company 'Acme Corp').Tier | Should -Be 'silver'
        (Invoke-MspTicketTriage -Summary 'Printer is out of toner').Tier | Should -Be 'silver'
    }
    It 'matches a several word keyword only when the words are next to each other' {
        (Invoke-MspTicketTriage -Summary 'The wi-fi is slow in the lobby').Category | Should -Be 'Network'   # positive control: wi, fi adjacent
        (Invoke-MspTicketTriage -Summary 'wi and fi are two words here').NeedsHuman | Should -BeTrue
    }
    It 'does not match a keyword inside a longer word' {
        (Invoke-MspTicketTriage -Summary 'the vpn is fine').Category | Should -Be 'Network'   # positive control
        (Invoke-MspTicketTriage -Summary 'the vpns are fine').NeedsHuman | Should -BeTrue
    }
    It 'reads the description as well as the summary' {
        (Invoke-MspTicketTriage -Summary 'help please').NeedsHuman | Should -BeTrue
        (Invoke-MspTicketTriage -Summary 'help please' -Description 'ransomware note on the file server').Category | Should -Be 'Security'
    }
    It 'finds device names that stand alone and nothing longer' {
        $r = Invoke-MspTicketTriage -Summary 'SRV-042 and srv-042 and WS-17, XSRV-0421-b, ABCDE-123, (DC-01).'
        $r.Devices | Should -Be @('SRV-042', 'WS-17', 'DC-01')
    }
    It 'takes a ticket from the pipeline and keeps its id' {
        $t = [pscustomobject]@{ id = 77; summary = 'Password reset for a new user'; company = [pscustomobject]@{ name = 'Birch Dental' } }
        $r = $t | Invoke-MspTicketTriage
        $r.TicketId | Should -Be 77
        $r.Category | Should -Be 'Access'
    }
}

Describe 'Invoke-MspTicketTriage -Apply' {
    BeforeEach {
        Send-MspWorld -StandIn $script:s -Tickets @(@{ id = 10; summary = 'Server down, backup failed'; company = 'Acme Co'; priorityId = 4 })
        $script:cw = Get-MspTestCwSession -StandIn $script:s
        $script:ticket = Get-ConnectWiseTicket -Session $script:cw -Id 10
    }
    It 'patches priority and board and adds a note that says why' {
        $r = Invoke-MspTicketTriage -Ticket $script:ticket -Apply -Session $script:cw
        $r.Category | Should -Be 'Server'
        $state = Get-MspStandInState -StandIn $script:s
        @($state.writes).method | Should -Be @('PATCH', 'POST')
        $patch = $state.writes[0].body
        @($patch).Count | Should -Be 2
        ($patch | Where-Object path -EQ '/priority').value.id | Should -Be $r.PriorityId
        ($patch | Where-Object path -EQ '/board').value.id | Should -Be $r.BoardId
        $state.writes[1].body.text | Should -BeLike 'Auto-triage: category Server*'
        @($state.tickets)[0].priority.id | Should -Be $r.PriorityId
    }
    It 'writes nothing without -Apply and nothing under -WhatIf' {
        $null = Invoke-MspTicketTriage -Ticket $script:ticket
        $null = Invoke-MspTicketTriage -Ticket $script:ticket -Apply -Session $script:cw -WhatIf
        @((Get-MspStandInState -StandIn $script:s).writes).Count | Should -Be 0
        $null = Invoke-MspTicketTriage -Ticket $script:ticket -Apply -Session $script:cw   # positive control: the same call without -WhatIf writes
        @((Get-MspStandInState -StandIn $script:s).writes).Count | Should -Be 2
    }
    It 'refuses -Apply with no session' {
        { Invoke-MspTicketTriage -Ticket $script:ticket -Apply } | Should -Throw '*needs a -Session*'
    }
}

Describe 'Seeded random worlds against the Python oracle' {
    BeforeAll {
        $script:seen = [System.Collections.Generic.HashSet[string]]::new()
        function Get-TriageWorld([int]$Seed) {
            $rnd = [System.Random]::new($Seed)
            function Pick($items) { $items[$rnd.Next(0, $items.Count)] }
            $phrases = @($script:rules.categories | ForEach-Object { $_.keywords }) + @($script:rules.urgentKeywords) + @($script:rules.calmKeywords)
            $noise = @('hello', 'please', 'thanks', 'my', 'the', 'is', 'not', 'working', 'since', 'yesterday', 'user', 'a', 'b', 'DOWN', 'Outage!', 'Email,', 'VPN?')
            $hosts = @('SRV-042', 'srv-042', 'WS-17', 'x-9', 'ABCDE-123', 'DC-01.', '(SRV-0420)', 'SRV-042-b', 'AB-1234', 'ab-12', '-WS-17')
            $companies = @('Acme Co', 'acme co', '  Birch   Dental ', 'Corner Bakery', 'Delta Freight', 'Unknown LLC', '', 'ACME CO', 'Acme Corp')
            $tickets = foreach ($i in 1..60) {
                $parts = foreach ($n in 1..$rnd.Next(1, 8)) {
                    switch ($rnd.Next(0, 4)) {
                        0 { (Pick $phrases) -replace ' ', (Pick @(' ', '-', ', ', '  ')) }
                        1 { Pick $noise }
                        2 { Pick $hosts }
                        3 { (Pick $phrases).ToUpperInvariant() }
                    }
                }
                [ordered]@{ id = $i; summary = ($parts -join (Pick @(' ', ' ', '; '))); description = $(if ($rnd.Next(0, 3) -eq 0) { (Pick $phrases) + ' ' + (Pick $noise) } else { '' }); company = (Pick $companies) }
            }
            @{ tickets = @($tickets) }
        }
    }
    It 'seed <seed>: category, priority, route, tier, keywords, urgent, calm and devices match the oracle for 60 tickets' -ForEach (1..25 | ForEach-Object { @{ seed = $_ } }) {
        $world = Get-TriageWorld -Seed $seed
        $want = Invoke-MspOracle -Kind triage -World $world
        $want.Count | Should -Be 60
        for ($i = 0; $i -lt 60; $i++) {
            $t = $world.tickets[$i]
            $got = Invoke-MspTicketTriage -Summary $t.summary -Description $t.description -Company $t.company
            $w = $want[$i]
            $line = '{0}|{1}|{2}|{3}|{4}|{5}|{6}|{7}|{8}' -f $got.Category, $got.Priority, $got.Route, $got.Tier, $got.NeedsHuman, ($got.Keywords -join ','), ($got.Urgent -join ','), ($got.Calm -join ','), ($got.Devices -join ',')
            $wantLine = '{0}|{1}|{2}|{3}|{4}|{5}|{6}|{7}|{8}' -f $w.Category, $w.Priority, $w.Route, $w.Tier, $w.NeedsHuman, ($w.Keywords -join ','), ($w.Urgent -join ','), ($w.Calm -join ','), ($w.Devices -join ',')
            $line | Should -BeExactly $wantLine -Because "ticket '$($t.summary)' ($($t.company)) in seed $seed"
            foreach ($mark in @("category:$($got.Category)", "tier:$($got.Tier)", "route:$($got.Route)", "level:$($got.Priority)", "human:$($got.NeedsHuman)", "urgent:$($got.Urgent.Count -gt 0)", "calm:$($got.Calm.Count -gt 0)", "devices:$($got.Devices.Count -gt 0)")) { $null = $script:seen.Add($mark) }
        }
    }
    It 'the 25 worlds reached every category, tier, route and level, and each kind of flag (so the comparison is not vacuous)' {
        $needed = @($script:rules.categories | ForEach-Object { "category:$($_.name)" }) + 'category:General', 'tier:platinum', 'tier:gold', 'tier:silver', 'tier:bronze',
            'route:Priority Desk', 'route:Security Desk', 'route:NOC', 'route:Field Services', 'route:Infrastructure', 'level:1', 'level:2', 'level:3', 'level:4',
            'human:True', 'human:False', 'urgent:True', 'urgent:False', 'calm:True', 'calm:False', 'devices:True', 'devices:False'
        $missing = @($needed | Where-Object { -not $script:seen.Contains($_) })
        $missing | Should -HaveCount 0 -Because "these were never produced: $($missing -join ', ')"
    }
}
