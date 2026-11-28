#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# The REST helpers (NinjaOne sign in and alerts, ConnectWise tickets and writes) against the stand-in servers in tests/msp_standin_server.py.
# Every refusal test runs a positive control first: the same call without the defect succeeds.

BeforeAll {
    . $PSScriptRoot/TestHelpers.ps1
    Import-Module (Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1') -Force
    $script:s = Open-MspStandIn
    $script:alert = @{ uid = '11111111-aaaa-bbbb-cccc-000000000001'; deviceId = 7; severity = 'MAJOR'; nodeClass = 'WINDOWS_SERVER' }
}

AfterAll { Close-MspStandIn -StandIn $script:s }

Describe 'Assert-MspBaseUrl' {
    It 'accepts https and http to loopback, and strips a trailing slash' {
        InModuleScope MspAutomation {
            Assert-MspBaseUrl -Url 'https://app.ninjarmm.com/' -What 'x' | Should -Be 'https://app.ninjarmm.com'
            Assert-MspBaseUrl -Url 'http://127.0.0.1:8080' -What 'x' | Should -Be 'http://127.0.0.1:8080'
            Assert-MspBaseUrl -Url 'https://h.example/v4_6_release/apis/3.0/' -What 'x' -AllowPath | Should -Be 'https://h.example/v4_6_release/apis/3.0'
        }
    }
    It 'refuses <why>' -ForEach @(
        @{ why = 'http to a real host'; url = 'http://app.ninjarmm.com' }
        @{ why = 'a user name in the address'; url = 'https://user:pw@app.ninjarmm.com' }
        @{ why = 'a query string'; url = 'https://app.ninjarmm.com?x=1' }
        @{ why = 'a fragment'; url = 'https://app.ninjarmm.com#x' }
        @{ why = 'a path where none is allowed'; url = 'https://app.ninjarmm.com/api' }
    ) {
        InModuleScope MspAutomation -Parameters @{ url = $url } {
            { Assert-MspBaseUrl -Url $url -What 'x' } | Should -Throw
        }
    }
    It 'never returns a path that still climbs: the address class has already resolved the dots' {
        InModuleScope MspAutomation {
            $out = Assert-MspBaseUrl -Url 'https://h.example/apis/../b' -What 'x' -AllowPath
            $out | Should -Be 'https://h.example/b'
            $out.Contains('..') | Should -BeFalse
        }
    }
}

Describe 'NinjaOne sign in' {
    BeforeEach { Send-MspWorld -StandIn $script:s -Alerts @($script:alert) }

    It 'signs in once with the form NinjaOne documents and keeps the token out of the session text' {
        $session = Get-MspTestNinjaSession -StandIn $script:s
        (Get-MspStandInState -StandIn $script:s).token_requests | Should -Be 1
        $session.Token | Should -BeOfType [securestring]
        ($session | Out-String) | Should -Not -Match ([regex]::Escape($script:s.Info.ninja_client_secret))
    }
    It 'refuses a wrong secret with the error word and never quotes the secret' {
        $cred = Get-MspTestCredential -User $script:s.Info.ninja_client_id -Secret $script:s.Info.ninja_client_secret
        { Connect-NinjaOne -BaseUrl $script:s.Info.ninja -Credential $cred } | Should -Not -Throw   # positive control
        $bad = Get-MspTestCredential -User $script:s.Info.ninja_client_id -Secret 'not the secret'
        $err = { Connect-NinjaOne -BaseUrl $script:s.Info.ninja -Credential $bad } | Should -Throw -PassThru
        $err.Exception.Message | Should -Match 'invalid_client'
        $err.Exception.Message | Should -Not -Match 'not the secret'
    }
    It 'refuses a scope the app was not given' {
        $cred = Get-MspTestCredential -User $script:s.Info.ninja_client_id -Secret $script:s.Info.ninja_client_secret
        { Connect-NinjaOne -BaseUrl $script:s.Info.ninja -Credential $cred -Scope monitoring } | Should -Not -Throw   # positive control
        { Connect-NinjaOne -BaseUrl $script:s.Info.ninja -Credential $cred -Scope 'monitoring management' } | Should -Throw '*invalid_scope*'
    }
    It 'renews the token once when the server has forgotten it, then carries on' {
        $session = Get-MspTestNinjaSession -StandIn $script:s
        Get-NinjaAlert -Session $session | Should -HaveCount 1   # positive control: no renewal needed
        (Get-MspStandInState -StandIn $script:s).token_requests | Should -Be 1
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/revoke-tokens'
        Get-NinjaAlert -Session $session | Should -HaveCount 1
        (Get-MspStandInState -StandIn $script:s).token_requests | Should -Be 2
    }
    It 'renews a token that is about to expire before using it' {
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ ninja_expires_in = 30 }
        $session = Get-MspTestNinjaSession -StandIn $script:s
        Get-NinjaAlert -Session $session | Should -HaveCount 1
        (Get-MspStandInState -StandIn $script:s).token_requests | Should -Be 2
    }
    It 'asks only for the monitoring scope by default' {
        $session = Get-MspTestNinjaSession -StandIn $script:s
        $session.Scope | Should -Be 'monitoring'
    }
}

Describe 'Get-NinjaAlert' {
    BeforeAll {
        Send-MspWorld -StandIn $script:s -Alerts @(
            @{ uid = 'aaaaaaaa-0000-0000-0000-000000000001'; deviceId = 1; sourceType = 'CONDITION_AGENT_DISK_FREE_SPACE' }
            @{ uid = 'aaaaaaaa-0000-0000-0000-000000000002'; deviceId = 2; sourceType = 'CONDITION_DNS' }
            @{ uid = 'aaaaaaaa-0000-0000-0000-000000000003'; deviceId = 2; sourceType = 'CONDITION_AGENT_DISK_FREE_SPACE' }
        )
        $script:ninja = Get-MspTestNinjaSession -StandIn $script:s
    }
    It 'lists every active alert' { Get-NinjaAlert -Session $script:ninja | Should -HaveCount 3 }
    It 'narrows by device, by uid and by source type' {
        Get-NinjaAlert -Session $script:ninja -DeviceId 2 | Should -HaveCount 2
        (Get-NinjaAlert -Session $script:ninja -Uid 'aaaaaaaa-0000-0000-0000-000000000003').deviceId | Should -Be 2
        Get-NinjaAlert -Session $script:ninja -SourceType CONDITION_DNS | Should -HaveCount 1
        Get-NinjaAlert -Session $script:ninja -DeviceId 99 | Should -HaveCount 0
    }
    It 'refuses a source type that is not an enum shaped word' {
        { Get-NinjaAlert -Session $script:ninja -SourceType 'x; drop' } | Should -Throw
    }
}

Describe 'Retry on 429 and 5xx' {
    BeforeEach {
        Send-MspWorld -StandIn $script:s -Alerts @($script:alert)
        $script:ninja = Get-MspTestNinjaSession -StandIn $script:s
        Mock -ModuleName MspAutomation Wait-MspInterval {}
    }
    It 'makes no wait when nothing fails' {
        Get-NinjaAlert -Session $script:ninja | Should -HaveCount 1
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 0 -Exactly
    }
    It 'waits what Retry-After says on each 429, then succeeds' {
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/fault' -Body @{ target = 'ninja'; status = 429; headers = @{ 'Retry-After' = '2' }; count = 2 }
        Get-NinjaAlert -Session $script:ninja | Should -HaveCount 1
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 2 -Exactly -ParameterFilter { $Seconds -eq 2 }
    }
    It 'doubles its own delay on a 503 with no Retry-After' {
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/fault' -Body @{ target = 'ninja'; status = 503; count = 3 }
        Get-NinjaAlert -Session $script:ninja | Should -HaveCount 1
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 1 -Exactly -ParameterFilter { $Seconds -eq 1 }
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 1 -Exactly -ParameterFilter { $Seconds -eq 2 }
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 1 -Exactly -ParameterFilter { $Seconds -eq 4 }
    }
    It 'gives up after four attempts and says so' {
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/fault' -Body @{ target = 'ninja'; status = 500; count = 4 }
        { Get-NinjaAlert -Session $script:ninja } | Should -Throw '*still failed after 4 attempts*'
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 3 -Exactly
    }
    It 'does not sleep for a Retry-After longer than the cap, it throws instead' {
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/fault' -Body @{ target = 'ninja'; status = 429; headers = @{ 'Retry-After' = '600' }; count = 1 }
        { Get-NinjaAlert -Session $script:ninja } | Should -Throw '*more than the 60 second cap*'
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 0 -Exactly
    }
    It 'survives a connection the server drops (the HTTP stack retries that itself)' {
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/fault' -Body @{ target = 'ninja'; drop = $true; count = 2 }
        Get-NinjaAlert -Session $script:ninja | Should -HaveCount 1
    }
    It 'retries a connection that is refused, then says it could not connect' {
        $cred = Get-MspTestCredential -User 'client-abc' -Secret 'x'
        { Connect-NinjaOne -BaseUrl 'http://127.0.0.1:1' -Credential $cred } | Should -Throw '*still failed after 4 attempts: the connection failed*'
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 3 -Exactly
    }
    It 'does not retry a 404, and a missing ticket comes back as nothing' {
        $cw = Get-MspTestCwSession -StandIn $script:s
        $before = (Get-MspStandInState -StandIn $script:s).cw_requests.Count
        Get-ConnectWiseTicket -Session $cw -Id 4242 | Should -BeNullOrEmpty
        (Get-MspStandInState -StandIn $script:s).cw_requests.Count | Should -Be ($before + 1)
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 0 -Exactly
    }
    It 'reads Retry-After as an HTTP date' {
        InModuleScope MspAutomation {
            $when = [datetimeoffset]::UtcNow.AddSeconds(30).ToString('r')
            Get-MspRetryWait -RetryAfter $when -Attempt 1 -BaseDelaySeconds 1 | Should -BeGreaterThan 20
            Get-MspRetryWait -RetryAfter $null -Attempt 3 -BaseDelaySeconds 1.5 | Should -Be 6
            Get-MspRetryWait -RetryAfter 'soon' -Attempt 2 -BaseDelaySeconds 1 | Should -Be 2
        }
    }
}

Describe 'ConnectWise session' {
    BeforeEach { Send-MspWorld -StandIn $script:s }

    It 'sends Basic company+public:private and the clientId on the first request' {
        $null = Get-MspTestCwSession -StandIn $script:s
        $seen = (Get-MspStandInState -StandIn $script:s).cw_headers_seen
        $expected = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("$($script:s.Info.cw_company)+$($script:s.Info.cw_public_key):$($script:s.Info.cw_private_key)"))
        $seen.authorization | Should -Be "Basic $expected"
        $seen.clientid | Should -Be $script:s.Info.cw_client_id
    }
    It 'refuses a wrong private key before any ticket is touched, and never quotes the key' {
        $good = Get-MspTestCredential -User $script:s.Info.cw_public_key -Secret $script:s.Info.cw_private_key
        { Connect-ConnectWise -ApiUrl $script:s.Info.connectwise -CompanyId $script:s.Info.cw_company -ClientId $script:s.Info.cw_client_id -Credential $good } | Should -Not -Throw   # positive control
        $bad = Get-MspTestCredential -User $script:s.Info.cw_public_key -Secret 'wrong-private'
        $err = { Connect-ConnectWise -ApiUrl $script:s.Info.connectwise -CompanyId $script:s.Info.cw_company -ClientId $script:s.Info.cw_client_id -Credential $bad } | Should -Throw -PassThru
        $err.Exception.Message | Should -Match '401'
        $err.Exception.Message | Should -Not -Match 'wrong-private'
    }
    It 'refuses a wrong clientId' {
        $good = Get-MspTestCredential -User $script:s.Info.cw_public_key -Secret $script:s.Info.cw_private_key
        { Connect-ConnectWise -ApiUrl $script:s.Info.connectwise -CompanyId $script:s.Info.cw_company -ClientId 'ffffffff-ffff-ffff' -Credential $good } | Should -Throw '*401*'
    }
    It 'makes no call with -SkipVerify' {
        Send-MspWorld -StandIn $script:s
        $good = Get-MspTestCredential -User $script:s.Info.cw_public_key -Secret 'whatever'
        $null = Connect-ConnectWise -ApiUrl $script:s.Info.connectwise -CompanyId $script:s.Info.cw_company -ClientId $script:s.Info.cw_client_id -Credential $good -SkipVerify
        (Get-MspStandInState -StandIn $script:s).cw_requests | Should -HaveCount 0
    }
    It 'refuses an address that is not https or loopback' {
        $good = Get-MspTestCredential -User $script:s.Info.cw_public_key -Secret $script:s.Info.cw_private_key
        { Connect-ConnectWise -ApiUrl 'http://na.myconnectwise.net/v4_6_release/apis/3.0' -CompanyId acme -ClientId $script:s.Info.cw_client_id -Credential $good -SkipVerify } | Should -Throw '*https*'
    }
}

Describe 'Get-ConnectWiseTicket' {
    BeforeEach {
        Send-MspWorld -StandIn $script:s -Tickets @(
            1..5 | ForEach-Object { @{ id = $_; summary = "Ticket $_"; closed = ($_ -in 2, 4) } }
        )
        $script:cw = Get-MspTestCwSession -StandIn $script:s
    }
    It 'follows forward-only paging across pages, in id order, with one request per page' {
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ cw_page_cap = 2 }
        $before = @((Get-MspStandInState -StandIn $script:s).cw_requests | Where-Object { $_.path -like '*/service/tickets' }).Count
        $rows = @(Get-ConnectWiseTicket -Session $script:cw)
        $rows.id | Should -Be @(1, 2, 3, 4, 5)
        @((Get-MspStandInState -StandIn $script:s).cw_requests | Where-Object { $_.path -like '*/service/tickets' }).Count | Should -Be ($before + 3)
    }
    It 'keeps only open tickets with -OpenOnly' {
        @(Get-ConnectWiseTicket -Session $script:cw).Count | Should -Be 5
        @(Get-ConnectWiseTicket -Session $script:cw -OpenOnly).id | Should -Be @(1, 3, 5)
    }
    It 'does not follow a next page on another host' {
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ cw_page_cap = 2; cw_next_override = 'http://127.0.0.1:9/v4_6_release/apis/3.0/service/tickets?pageId=2' }
        { Get-ConnectWiseTicket -Session $script:cw } | Should -Throw '*outside its own API*'
    }
    It 'does not follow a next page under another path on the same host' {
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ cw_page_cap = 2; cw_next_override = ([uri]$script:s.Info.connectwise).GetLeftPart([System.UriPartial]::Authority) + '/v2/alerts' }
        { Get-ConnectWiseTicket -Session $script:cw } | Should -Throw '*outside its own API*'
    }
    It 'stops a cursor that loops back to the start' {
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ cw_page_cap = 5; cw_loop_back = $false }
        @(Get-ConnectWiseTicket -Session $script:cw).Count | Should -Be 5   # positive control: a normal run ends
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ cw_page_cap = 5; cw_loop_back = $true }
        { Get-ConnectWiseTicket -Session $script:cw } | Should -Throw '*twice*'
    }
    It 'asks for forward-only paging on every page of the list' {
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ cw_page_cap = 2 }
        $null = @(Get-ConnectWiseTicket -Session $script:cw)
        $pages = @((Get-MspStandInState -StandIn $script:s).cw_requests | Where-Object { $_.path -like '*/service/tickets' })
        $pages | Should -HaveCount 3
        @($pages.pagination | Select-Object -Unique) | Should -Be @('forward-only')
    }
    It 'refuses an answer that is not a list' {
        @(Get-ConnectWiseTicket -Session $script:cw).Count | Should -Be 5   # positive control
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/fault' -Body @{ target = 'cw'; status = 200; body = @{ not = 'a list' } }
        { Get-ConnectWiseTicket -Session $script:cw } | Should -Throw '*not a list*'
    }
    It 'reads one ticket by id' {
        (Get-ConnectWiseTicket -Session $script:cw -Id 3).summary | Should -Be 'Ticket 3'
    }
}

Describe 'ConnectWise writes' {
    BeforeEach {
        Send-MspWorld -StandIn $script:s -Tickets @(@{ id = 10; summary = 'Existing' })
        $script:cw = Get-MspTestCwSession -StandIn $script:s
    }
    It 'creates a ticket with a priority and a first note' {
        $made = New-ConnectWiseTicket -Session $script:cw -Summary 'Disk space low on SRV-042' -CompanyId 5 -PriorityId 2 -InitialDescription 'Raised by NinjaOne.'
        $made.priority.id | Should -Be 2
        $state = Get-MspStandInState -StandIn $script:s
        @($state.writes).Count | Should -Be 1
        $state.writes[0].body.company.id | Should -Be 5
        @($state.notes.PSObject.Properties.Value[0]).text | Should -Be 'Raised by NinjaOne.'
    }
    It 'writes nothing under -WhatIf' {
        $null = New-ConnectWiseTicket -Session $script:cw -Summary 'real' -CompanyId 5   # positive control
        $n = @((Get-MspStandInState -StandIn $script:s).writes).Count
        $null = New-ConnectWiseTicket -Session $script:cw -Summary 'dry' -CompanyId 5 -WhatIf
        $null = Update-ConnectWiseTicket -Session $script:cw -Id 10 -PriorityId 1 -WhatIf
        $null = Add-ConnectWiseTicketNote -Session $script:cw -TicketId 10 -Text 'dry' -WhatIf
        @((Get-MspStandInState -StandIn $script:s).writes).Count | Should -Be $n
    }
    It 'refuses a summary over 100 characters, and a blank one' {
        { New-ConnectWiseTicket -Session $script:cw -Summary ('x' * 100) -CompanyId 5 } | Should -Not -Throw   # positive control
        $n = @((Get-MspStandInState -StandIn $script:s).cw_requests).Count
        { New-ConnectWiseTicket -Session $script:cw -Summary ('x' * 101) -CompanyId 5 } | Should -Throw
        { New-ConnectWiseTicket -Session $script:cw -Summary '   ' -CompanyId 5 } | Should -Throw
        @((Get-MspStandInState -StandIn $script:s).cw_requests).Count | Should -Be $n -Because 'both are refused before any request is sent'
    }
    It 'refuses a priority this tenant does not have, as the 400 it is' {
        { New-ConnectWiseTicket -Session $script:cw -Summary 'ok' -CompanyId 5 -PriorityId 3 } | Should -Not -Throw   # positive control
        { New-ConnectWiseTicket -Session $script:cw -Summary 'ok' -CompanyId 5 -PriorityId 9 } | Should -Throw '*400*'
    }
    It 'patches the priority and refuses an empty patch' {
        (Update-ConnectWiseTicket -Session $script:cw -Id 10 -PriorityId 1).priority.name | Should -Be 'Priority 1 - Critical'
        { Update-ConnectWiseTicket -Session $script:cw -Id 10 } | Should -Throw '*nothing to change*'
        { Update-ConnectWiseTicket -Session $script:cw -Id 999 -PriorityId 1 } | Should -Throw '*404*'
    }
    It 'adds a note and refuses a blank one' {
        (Add-ConnectWiseTicketNote -Session $script:cw -TicketId 10 -Text 'checked' -Internal).internalAnalysisFlag | Should -BeTrue
        $n = @((Get-MspStandInState -StandIn $script:s).cw_requests).Count
        { Add-ConnectWiseTicketNote -Session $script:cw -TicketId 10 -Text ' ' } | Should -Throw
        @((Get-MspStandInState -StandIn $script:s).cw_requests).Count | Should -Be $n -Because 'a blank note is refused before any request is sent'
    }
}

Describe 'Rules files' {
    It 'load and pass their own checks' {
        InModuleScope MspAutomation {
            (Get-MspRuleSet -Name remediation).rules | Should -Not -BeNullOrEmpty
            (Get-MspRuleSet -Name triage).categories | Should -Not -BeNullOrEmpty
        }
    }
    It 'refuse a table that is wrong: <why>' -ForEach @(
        @{ why = 'an action the module does not have'; edit = { param($r) $r.rules[0].action = 'format-disk' } }
        @{ why = 'a rule id twice'; edit = { param($r) $r.rules[1].id = $r.rules[0].id } }
        @{ why = 'a risk that is neither low nor high'; edit = { param($r) $r.rules[0].risk = 'medium' } }
        @{ why = 'a severity mapped to a level that does not exist'; edit = { param($r) $r.severityLevel.CRITICAL = 9 } }
        @{ why = 'priority levels out of order'; edit = { param($r) $r.priorityLevels[0].level = 2 } }
    ) {
        InModuleScope MspAutomation -Parameters @{ edit = $edit } {
            $good = Join-Path ([System.IO.Path]::GetTempPath()) ('rules-' + [guid]::NewGuid().ToString('N') + '.json')
            try {
                $rules = Get-Content -LiteralPath (Join-Path $script:MspModuleRoot 'data/remediation_rules.json') -Raw | ConvertFrom-Json -Depth 20
                $rules | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $good -Encoding utf8
                { Get-MspRuleSet -Name remediation -Path $good } | Should -Not -Throw   # positive control: the copy loads
                & $edit $rules
                $rules | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath $good -Encoding utf8
                { Get-MspRuleSet -Name remediation -Path $good } | Should -Throw
            }
            finally { Remove-Item -LiteralPath $good -Force -ErrorAction SilentlyContinue }
        }
    }
}
