#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# Incident response helpers: the ransomware triage reads real files in a temporary tree (real bytes, real timestamps, no stand-in), the inbox rule audit and the rule switch run against an in-memory Graph
# that keeps state, so a disable has to show up in the next read. Every refusal and every "not flagged" case has a positive control beside it, and 25 seeded random trees are checked against a count made
# in the test with no code shared with the module.

BeforeDiscovery { . $PSScriptRoot/IncidentTemplates.ps1 }

BeforeAll {
    Import-Module (Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1') -Force
    $script:root = Join-Path ([System.IO.Path]::GetTempPath()) ('msp-incident-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    $script:seq = 0

    function Get-TreeFolder { $script:seq++; $d = Join-Path $script:root "t$($script:seq)"; $null = New-Item -ItemType Directory -Path $d -Force; $d }
    function Get-RandomByte([int]$Count, [int]$Seed) { $b = [byte[]]::new($Count); [System.Random]::new($Seed).NextBytes($b); $b }
    function Add-Signed([string]$Dir, [string]$Name, [byte[]]$Head, [int]$Seed) {
        $b = [byte[]]::new(6000); [System.Random]::new($Seed).NextBytes($b); [Array]::Copy($Head, $b, $Head.Length)
        [System.IO.File]::WriteAllBytes((Join-Path $Dir $Name), $b)
    }
    function Add-CleanSet([string]$Dir) {
        Add-Signed $Dir 'budget.docx' -Head ([byte[]](0x50, 0x4B, 3, 4)) -Seed 1
        Add-Signed $Dir 'sheet.xlsx' -Head ([byte[]](0x50, 0x4B, 3, 4)) -Seed 2
        Add-Signed $Dir 'scan.pdf' -Head ([byte[]](0x25, 0x50, 0x44, 0x46)) -Seed 3
        Add-Signed $Dir 'photo.jpg' -Head ([byte[]](0xFF, 0xD8, 0xFF, 0xE0)) -Seed 4
        Add-Signed $Dir 'logo.png' -Head ([byte[]](0x89, 0x50, 0x4E, 0x47)) -Seed 5
        [System.IO.File]::WriteAllText((Join-Path $Dir 'minutes.txt'), ('The team met on Monday and agreed the new backup window for the file server. ' * 80))
        [System.IO.File]::WriteAllText((Join-Path $Dir 'clients.csv'), ((1..300 | ForEach-Object { "$_,Acme $_,active" }) -join "`n"))
    }
    function Add-Encrypted([string]$Dir, [string]$Name, [int]$Seed) { [System.IO.File]::WriteAllBytes((Join-Path $Dir $Name), (Get-RandomByte -Count 6000 -Seed $Seed)) }
    function Add-Note([string]$Dir, [string]$Name = 'README_DECRYPT.txt') {
        [System.IO.File]::WriteAllText((Join-Path $Dir $Name), "Your files are encrypted. To decrypt them you must pay in bitcoin. Do not rename the files.")
    }
    function Get-TreeFingerprint([string]$Dir) {
        (Get-ChildItem -LiteralPath $Dir -Recurse -File -Force | Sort-Object FullName | ForEach-Object { '{0}|{1}|{2}|{3}' -f $_.FullName, $_.Length, $_.LastWriteTimeUtc.Ticks, (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash }) -join "`n"
    }
}

AfterAll { if (Test-Path $script:root) { Remove-Item -LiteralPath $script:root -Recurse -Force } }

Describe 'Inbox rule audit and switch' {
    BeforeAll {
        . $PSScriptRoot/IncidentTemplates.ps1
        function Initialize-Graph([string[]]$Names) {
            $rules = [ordered]@{}
            $i = 0
            foreach ($n in $Names) {
                $i++
                $t = $script:templates[$n]
                $rule = @{ id = "RULE$i"; displayName = $n; sequence = $i; isEnabled = $true; hasError = $false; isReadOnly = $false; actions = $t.Actions }
                if ($t.ContainsKey('Conditions')) { $rule.conditions = $t.Conditions }
                $rules["RULE$i"] = $rule
            }
            $script:state.rules = $rules
            $script:state.writes.Clear()
            $script:state.patchStatus = 200
            $script:state.sticky = $false
        }
        $script:state = @{ rules = [ordered]@{}; folders = @{ 'F-RSS' = 'RSS Subscriptions'; 'F-PROJ' = 'Projects' }; writes = [System.Collections.Generic.List[string]]::new(); patchStatus = 200; sticky = $false }
        # a mock body runs in a scope of its own, so the in-memory Graph is handed over through the app domain, not a variable
        [System.AppDomain]::CurrentDomain.SetData('MspIncidentGraph', $script:state)
        Mock -ModuleName MspAutomation Invoke-MspGraphRequest {
            $g = [System.AppDomain]::CurrentDomain.GetData('MspIncidentGraph')
            $reply = { param([int]$Code, $Body) [pscustomobject]@{ StatusCode = $Code; Headers = @{}; Content = $(if ($null -ne $Body) { ConvertTo-Json -InputObject $Body -Depth 10 -Compress } else { '' }) } }
            if ($Method -eq 'GET' -and $Path -match '/mailFolders/inbox/messageRules$') { return & $reply 200 @{ value = @($g.rules.Values) } }
            if ($Path -match '/mailFolders/inbox/messageRules/([^/]+)$') {
                $id = $Matches[1]
                if (-not $g.rules.Contains($id)) { return & $reply 404 @{ error = @{ code = 'ErrorItemNotFound' } } }
                if ($Method -eq 'GET') { return & $reply 200 $g.rules[$id] }
                if ($Method -eq 'PATCH') {
                    $g.writes.Add("PATCH $id")
                    if ($g.patchStatus -ne 200) { return & $reply $g.patchStatus @{ error = @{ code = 'ErrorAccessDenied' } } }
                    if (-not $g.sticky) { $g.rules[$id].isEnabled = [bool]$Body.isEnabled }
                    return & $reply 200 $g.rules[$id]
                }
            }
            if ($Method -eq 'GET' -and $Path -match '/mailFolders/([^/]+)$' -and $Path -notmatch 'messageRules') {
                $fid = [uri]::UnescapeDataString($Matches[1])
                if ($g.folders.ContainsKey($fid)) { return & $reply 200 @{ id = $fid; displayName = $g.folders[$fid] } }
                return & $reply 404 @{ error = @{ code = 'ErrorItemNotFound' } }
            }
            return & $reply 400 @{ error = @{ code = 'unexpected' } }
        }
        . $PSScriptRoot/TestHelpers.ps1
        $script:session = [pscustomobject]@{ PSTypeName = 'MspAutomation.GraphSession'; BaseUrl = 'https://graph.microsoft.com'; Token = (Get-MspTestSecureString -Text 'placeholder-token') }
        function Get-Audit { Get-MspInboxRuleFinding -Session $script:session -UserPrincipalName 'ada@acme.example' -InternalDomain 'acme.example' }
    }

    It 'gives each kind of rule the risk the table says (with a control for every kind it must not flag)' -ForEach @(
        $script:templates.GetEnumerator() | ForEach-Object { @{ Name = $_.Key; Risk = $_.Value.Risk } }
    ) {
        Initialize-Graph @($Name)
        $r = Get-Audit
        $r.RulesRead | Should -Be 1
        $r.Rules[0].Risk | Should -Be $Risk
    }
    It 'names the outside address a rule forwards to, and no address for an inside forward' {
        Initialize-Graph @('fwd-outside', 'fwd-inside')
        $r = Get-Audit
        $r.Rules[0].ForwardTargets | Should -Be @('attacker@evil.example')
        $r.Rules[1].ForwardTargets | Should -HaveCount 0
        $r.Verdict | Should -Be 'Suspicious'
        $r.High | Should -HaveCount 1
    }
    It 'counts every forward as outside when no internal domain is given' {
        Initialize-Graph @('fwd-inside')
        (Get-MspInboxRuleFinding -Session $script:session -UserPrincipalName 'ada@acme.example').Rules[0].Risk | Should -Be 'High'
    }
    It 'says Clear for a mailbox with only harmless rules and Review when the worst is Medium' {
        Initialize-Graph @('fwd-inside', 'move-projects', 'plain-category')
        (Get-Audit).Verdict | Should -Be 'Clear'
        Initialize-Graph @('fwd-inside', 'delete-lunch')
        (Get-Audit).Verdict | Should -Be 'Review'
        Initialize-Graph @()
        (Get-Audit).Verdict | Should -Be 'Clear'
    }
    It 'agrees with the table on 25 seeded random mailboxes' -ForEach (1..25 | ForEach-Object { @{ Seed = $_ } }) {
        $rng = [System.Random]::new($Seed + 500)
        $keys = @($script:templates.Keys)
        $count = $rng.Next(0, 9)
        $names = @(for ($i = 0; $i -lt $count; $i++) { $keys[$rng.Next(0, $keys.Count)] })
        Initialize-Graph $names
        $r = Get-Audit
        $r.RulesRead | Should -Be $count
        for ($i = 0; $i -lt $count; $i++) { $r.Rules[$i].Risk | Should -Be $script:templates[$names[$i]].Risk }
        $worst = @($names | ForEach-Object { $script:templates[$_].Risk })
        $expect = if ($worst -contains 'High') { 'Suspicious' } elseif ($worst -contains 'Medium') { 'Review' } else { 'Clear' }
        $r.Verdict | Should -Be $expect
    }
    It 'reads nothing but GET calls' {
        Initialize-Graph @('fwd-outside', 'move-rss-all')
        $null = Get-Audit
        $script:state.writes | Should -HaveCount 0
    }

    Context 'Set-MspInboxRuleEnabled' {
        BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {}; Initialize-Graph @('fwd-outside', 'delete-lunch') }
        It 'switches a rule off, reads it back, and the next audit shows it off' {
            $r = Set-MspInboxRuleEnabled -Session $script:session -UserPrincipalName 'ada@acme.example' -RuleId 'RULE1' -Enabled $false
            $r.Outcome | Should -Be 'Complete'
            $r.Before | Should -BeTrue
            $r.After | Should -BeFalse
            $r.Name | Should -Be 'fwd-outside'
            (Get-Audit).Rules[0].Enabled | Should -BeFalse
            (Get-Audit).Rules[1].Enabled | Should -BeTrue
        }
        It 'switches it back on (the undo) and says NoChange without writing when the state is already wanted' {
            $null = Set-MspInboxRuleEnabled -Session $script:session -UserPrincipalName 'ada@acme.example' -RuleId 'RULE1' -Enabled $false
            (Set-MspInboxRuleEnabled -Session $script:session -UserPrincipalName 'ada@acme.example' -RuleId 'RULE1' -Enabled $true).Outcome | Should -Be 'Complete'
            $writes = $script:state.writes.Count
            (Set-MspInboxRuleEnabled -Session $script:session -UserPrincipalName 'ada@acme.example' -RuleId 'RULE1' -Enabled $true).Outcome | Should -Be 'NoChange'
            $script:state.writes.Count | Should -Be $writes
        }
        It 'plans under -WhatIf and writes nothing' {
            $r = Set-MspInboxRuleEnabled -Session $script:session -UserPrincipalName 'ada@acme.example' -RuleId 'RULE1' -Enabled $false -WhatIf
            $r.Outcome | Should -Be 'WhatIf'
            $script:state.writes | Should -HaveCount 0
            $script:state.rules['RULE1'].isEnabled | Should -BeTrue
        }
        It 'reports NotFound for a rule that does not exist, and Failed when the write is refused, leaving the rule as it was' {
            (Set-MspInboxRuleEnabled -Session $script:session -UserPrincipalName 'ada@acme.example' -RuleId 'NOPE' -Enabled $false).Outcome | Should -Be 'NotFound'
            $script:state.patchStatus = 403
            $r = Set-MspInboxRuleEnabled -Session $script:session -UserPrincipalName 'ada@acme.example' -RuleId 'RULE1' -Enabled $false
            $r.Outcome | Should -Be 'Failed'
            $script:state.rules['RULE1'].isEnabled | Should -BeTrue
        }
        It 'does not call a write Complete when the fresh read still shows the old state' {
            $script:state.sticky = $true
            $r = Set-MspInboxRuleEnabled -Session $script:session -UserPrincipalName 'ada@acme.example' -RuleId 'RULE1' -Enabled $false
            $r.Outcome | Should -Be 'Mismatch'
            $r.After | Should -BeTrue
        }
        It 'refuses a rule id that could change the route' {
            { Set-MspInboxRuleEnabled -Session $script:session -UserPrincipalName 'ada@acme.example' -RuleId '../x' -Enabled $false } | Should -Throw
        }
    }
}

Describe 'Invoke-MspRansomwareTriage' {
    It 'flags nothing in a clean tree, although a docx, a pdf, a jpg and a png are high entropy (their signatures match)' {
        $d = Get-TreeFolder; Add-CleanSet $d
        $r = Invoke-MspRansomwareTriage -Path $d
        $r.Verdict | Should -Be 'None'
        $r.FilesScanned | Should -Be 7
        $r.Flagged | Should -HaveCount 0
        $r.RansomNotes | Should -HaveCount 0
        $r.Burst | Should -BeNullOrEmpty
        $r.RestorePoint | Should -BeNullOrEmpty
    }
    It 'flags a renamed encrypted file with both reasons and finds the note by its words' {
        $d = Get-TreeFolder; Add-CleanSet $d
        Add-Encrypted $d 'contract.docx.locked' -Seed 11
        Add-Note $d
        $r = Invoke-MspRansomwareTriage -Path $d
        $r.EncryptedContent | Should -Be 1
        $r.DoubleExtension | Should -Be 1
        $r.RansomNotes | Should -HaveCount 1
        $r.Verdict | Should -Be 'Likely'
        @($r.Flagged[0].Reasons | Sort-Object) | Should -Be @('DoubleExtension', 'EncryptedContent')
        $r.SuspiciousExtensions[0].Extension | Should -Be '.locked'
    }
    It 'flags an encrypted file that kept its name, because the signature is gone and the bytes are random' {
        $d = Get-TreeFolder; Add-CleanSet $d
        Add-Encrypted $d 'payroll.xlsx' -Seed 12
        $r = Invoke-MspRansomwareTriage -Path $d
        $r.EncryptedContent | Should -Be 1
        $r.DoubleExtension | Should -Be 0
        $r.Verdict | Should -Be 'Possible'
        $r.Flagged[0].Path | Should -BeLike '*payroll.xlsx'
    }
    It 'does not call a note-named text file a note unless its words say so (control: the same name with the words is one)' {
        $d = Get-TreeFolder
        [System.IO.File]::WriteAllText((Join-Path $d 'readme_first.txt'), 'Welcome to the finance share. Please keep file names short and use the folders below.')
        (Invoke-MspRansomwareTriage -Path $d).RansomNotes | Should -HaveCount 0
        Add-Note $d 'readme_first.txt'
        (Invoke-MspRansomwareTriage -Path $d).RansomNotes | Should -HaveCount 1
    }
    It 'does not call a known extension followed by another known one a double extension (control: followed by an unknown one it is)' {
        $d = Get-TreeFolder
        [System.IO.File]::WriteAllText((Join-Path $d 'invoice.pdf.txt'), ('Notes about the invoice that was exported to pdf last week and checked by the team. ' * 40))
        $r = Invoke-MspRansomwareTriage -Path $d
        $r.DoubleExtension | Should -Be 0
        $r.Verdict | Should -Be 'None'
        Add-Encrypted $d 'invoice.pdf.enc' -Seed 41
        (Invoke-MspRansomwareTriage -Path $d).DoubleExtension | Should -Be 1
    }
    It 'counts a file under 512 bytes as too small and never flags it on content' {
        $d = Get-TreeFolder
        [System.IO.File]::WriteAllBytes((Join-Path $d 'tiny.docx'), (Get-RandomByte -Count 300 -Seed 21))
        $r = Invoke-MspRansomwareTriage -Path $d
        $r.TooSmall | Should -Be 1
        $r.Flagged | Should -HaveCount 0
    }
    It 'reports the busiest 10 minute burst of flagged writes and the earliest flagged time as the restore point' {
        $d = Get-TreeFolder; Add-CleanSet $d
        $t0 = [datetime]::new(2026, 12, 14, 2, 0, 0, [System.DateTimeKind]::Utc)
        foreach ($i in 1..6) { Add-Encrypted $d "a$i.docx.locked" -Seed (100 + $i); (Get-Item (Join-Path $d "a$i.docx.locked")).LastWriteTimeUtc = $t0.AddMinutes($i) }
        foreach ($i in 1..3) { Add-Encrypted $d "b$i.docx.locked" -Seed (200 + $i); (Get-Item (Join-Path $d "b$i.docx.locked")).LastWriteTimeUtc = $t0.AddHours(3).AddMinutes(30 * $i) }
        $r = Invoke-MspRansomwareTriage -Path $d
        $r.Burst.Files | Should -Be 6
        $r.Burst.From | Should -Be $t0.AddMinutes(1)
        $r.Burst.To | Should -Be $t0.AddMinutes(6)
        $r.RestorePoint | Should -Be $t0.AddMinutes(1)
        $r.NextSteps | Should -HaveCount 5
        ($r.NextSteps -join ' ') | Should -Match '2026-12-14 02:01 UTC'
    }
    It 'changes nothing: every byte and every timestamp is the same afterwards' {
        $d = Get-TreeFolder; Add-CleanSet $d; Add-Encrypted $d 'x.docx.locked' -Seed 31; Add-Note $d
        $before = Get-TreeFingerprint $d
        $null = Invoke-MspRansomwareTriage -Path $d
        Get-TreeFingerprint $d | Should -Be $before
    }
    It 'stops at MaxFiles and says so, and refuses a path that is not a folder' {
        $d = Get-TreeFolder; Add-CleanSet $d
        $r = Invoke-MspRansomwareTriage -Path $d -MaxFiles 3
        $r.Truncated | Should -BeTrue
        $r.FilesScanned | Should -Be 3
        (Invoke-MspRansomwareTriage -Path $d).Truncated | Should -BeFalse
        { Invoke-MspRansomwareTriage -Path (Join-Path $d 'budget.docx') } | Should -Throw
    }
    It 'agrees with a count made in the test on 25 seeded random trees' -ForEach (1..25 | ForEach-Object { @{ Seed = $_ } }) {
        $rng = [System.Random]::new($Seed)
        $d = Get-TreeFolder
        $nested = Join-Path $d 'sub'; $null = New-Item -ItemType Directory -Path $nested
        $clean = $rng.Next(0, 6); $inPlace = $rng.Next(0, 6); $double = $rng.Next(0, 6); $notes = $rng.Next(0, 3)
        $n = 0
        for ($i = 1; $i -le $clean; $i++) { Add-Signed $(if ($i % 2) { $d } else { $nested }) "c$i.docx" -Head ([byte[]](0x50, 0x4B, 3, 4)) -Seed ($Seed * 1000 + $i); $n++ }
        for ($i = 1; $i -le $inPlace; $i++) { Add-Encrypted $(if ($i % 2) { $d } else { $nested }) "p$i.pdf" -Seed ($Seed * 1000 + 100 + $i); $n++ }
        for ($i = 1; $i -le $double; $i++) { Add-Encrypted $d "d$i.xlsx.crypt" -Seed ($Seed * 1000 + 200 + $i); $n++ }
        for ($i = 1; $i -le $notes; $i++) { Add-Note $nested "HOW_TO_DECRYPT_$i.txt"; $n++ }
        $r = Invoke-MspRansomwareTriage -Path $d
        $expectEncrypted = $inPlace + $double
        $r.FilesScanned | Should -Be $n
        $r.EncryptedContent | Should -Be $expectEncrypted
        $r.DoubleExtension | Should -Be $double
        $r.RansomNotes | Should -HaveCount $notes
        $expectVerdict = if ($expectEncrypted -ge 5 -or ($expectEncrypted -ge 1 -and $notes -ge 1)) { 'Likely' } elseif ($expectEncrypted -gt 0 -or $notes -gt 0) { 'Possible' } else { 'None' }
        $r.Verdict | Should -Be $expectVerdict
    }
}
