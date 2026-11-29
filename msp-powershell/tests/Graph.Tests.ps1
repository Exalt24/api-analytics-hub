#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# The Microsoft Graph client of the module: the session, reading a user ($select, 404), paging that follows @odata.nextLink only on its own host, and the throttling rules of the saved Graph pages.
# Every refusal runs a positive control first. The server is the stand-in written from the saved pages (tests/graph_users_fake.py).

BeforeAll {
    . $PSScriptRoot/TestHelpers.ps1
    Import-Module (Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1') -Force
    $script:s = Open-MspStandIn
    $script:sku = '11111111-aaaa-4aaa-8aaa-000000000001'
    function Open-Graph([int]$Users = 1, [hashtable]$Extra = @{}) {
        $spec = @{ skus = @(@{ skuId = $script:sku; partNumber = 'O365_BUSINESS_PREMIUM'; enabled = 5 })
            users = @(1..$Users | ForEach-Object { @{ id = ('a0000000-0000-4000-8000-{0:d12}' -f $_); upn = "user$_@acme.example"; usageLocation = 'US' } }) }
        foreach ($k in $Extra.Keys) { $spec[$k] = $Extra[$k] }
        Send-MspSeed -StandIn $script:s -World @{ graph = $spec }
        $script:graph = Get-MspTestGraphSession -StandIn $script:s
    }
}

AfterAll { Close-MspStandIn -StandIn $script:s }

Describe 'Connect-MspGraph' {
    It 'builds a session for graph.microsoft.com without sending anything and keeps the token a SecureString' {
        $token = Get-MspTestSecureString -Text 'not-a-real-token-value'
        $session = Connect-MspGraph -Token $token
        $session.BaseUrl | Should -Be 'https://graph.microsoft.com'
        $session.Token | Should -BeOfType ([securestring])
        ($session | ConvertTo-Json -Depth 3) | Should -Not -Match 'not-a-real-token-value'
    }
    It 'refuses <why>, and the same call without the defect works' -ForEach @(
        @{ why = 'plain http to a real host'; url = 'http://graph.microsoft.com'; good = 'https://graph.microsoft.com' }
        @{ why = 'a host it was not given'; url = 'https://graph.contoso.example'; good = 'https://graph.microsoft.com' }
        @{ why = 'a user name in the address'; url = 'https://user@graph.microsoft.com'; good = 'https://graph.microsoft.com' }
        @{ why = 'a path in the address'; url = 'https://graph.microsoft.com/v1.0'; good = 'https://graph.microsoft.com' }
        @{ why = 'a query in the address'; url = 'https://graph.microsoft.com?x=1'; good = 'https://graph.microsoft.com' }
    ) {
        $token = Get-MspTestSecureString -Text 'placeholder-token'
        { Connect-MspGraph -BaseUrl $good -Token $token } | Should -Not -Throw
        { Connect-MspGraph -BaseUrl $url -Token $token } | Should -Throw
    }
    It 'accepts a national cloud host only when it is named, and http to a loopback stand-in' {
        $token = Get-MspTestSecureString -Text 'placeholder-token'
        { Connect-MspGraph -BaseUrl 'https://graph.microsoft.us' -Token $token } | Should -Throw '*AllowedHost*'
        (Connect-MspGraph -BaseUrl 'https://graph.microsoft.us' -Token $token -AllowedHost 'graph.microsoft.us').BaseUrl | Should -Be 'https://graph.microsoft.us'
        (Connect-MspGraph -BaseUrl 'http://127.0.0.1:9' -Token $token).BaseUrl | Should -Be 'http://127.0.0.1:9'
    }
}

Describe 'Get-MspGraphUser' {
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }
    It 'returns only the default properties unless -Select names more, because Graph does not return accountEnabled otherwise' {
        Open-Graph
        $plain = Get-MspGraphUser -Session $script:graph -UserPrincipalName 'user1@acme.example'
        $plain.PSObject.Properties.Name | Should -Not -Contain 'accountEnabled'
        $plain.userPrincipalName | Should -Be 'user1@acme.example'
        $picked = Get-MspGraphUser -Session $script:graph -UserPrincipalName 'user1@acme.example' -Select accountEnabled, usageLocation
        $picked.accountEnabled | Should -BeTrue
        $picked.usageLocation | Should -Be 'US'
        $seen = @((Get-MspStandInState -StandIn $script:s).graph_requests | Where-Object { $_.path -like '*/users/user1*' })
        $seen[1].query.'$select' | Should -Be 'accountEnabled,usageLocation'
    }
    It 'gives $null for a user Graph says is not there' {
        Open-Graph
        Get-MspGraphUser -Session $script:graph -UserPrincipalName 'user1@acme.example' | Should -Not -BeNullOrEmpty
        Get-MspGraphUser -Session $script:graph -UserPrincipalName 'nobody@acme.example' | Should -BeNullOrEmpty
    }
    It 'lists every user once, in order, across pages' {
        Open-Graph -Users 7
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ graph_page = 7 }
        $all = @(Get-MspGraphUser -Session $script:graph -All)
        $all.Count | Should -Be 7
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ graph_page = 2 }
        $paged = @(Get-MspGraphUser -Session $script:graph -All -Select accountEnabled, userPrincipalName)
        @($paged.userPrincipalName) | Should -Be @($all.userPrincipalName)
        $paged[0].accountEnabled | Should -BeTrue
    }
    It 'follows the next link only on its own host and under /v1.0/' {
        Open-Graph -Users 4
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ graph_page = 2 }
        @(Get-MspGraphUser -Session $script:graph -All).Count | Should -Be 4      # positive control
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ graph_next_override = 'http://127.0.0.1:9/v1.0/users?$skiptoken=x' }
        { Get-MspGraphUser -Session $script:graph -All } | Should -Throw '*outside its own API*'
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ graph_next_override = ($script:s.Info.graph + '/other/users?$skiptoken=x') }
        { Get-MspGraphUser -Session $script:graph -All } | Should -Throw '*outside its own API*'
    }
    It 'refuses a next link that loops back instead of reading for ever' {
        Open-Graph -Users 4
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ graph_page = 2; graph_loop_back = $true }
        { Get-MspGraphUser -Session $script:graph -All } | Should -Throw '*twice*'
    }
}

Describe 'Throttling and errors' {
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }
    It 'waits what Retry-After says on a 429 and then succeeds' {
        Open-Graph
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/fault' -Body @{ target = 'graph'; status = 429; headers = @{ 'Retry-After' = '2' }; count = 2 }
        (Get-MspGraphUser -Session $script:graph -UserPrincipalName 'user1@acme.example').userPrincipalName | Should -Be 'user1@acme.example'
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 2 -Exactly -ParameterFilter { $Seconds -eq 2 }
    }
    It 'hands back a wait over the cap as an error instead of sleeping, and never quotes the token' {
        Open-Graph
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/fault' -Body @{ target = 'graph'; status = 429; headers = @{ 'Retry-After' = '120' }; count = 1 }
        $message = try { Get-MspGraphUser -Session $script:graph -UserPrincipalName 'user1@acme.example'; '' } catch { $_.Exception.Message }
        $message | Should -BeLike '*asks to wait 120 seconds*'
        $message | Should -Not -Match $script:s.Info.graph_token
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 0 -Exactly
    }
    It 'tries a 503 again and then answers' {
        Open-Graph
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/fault' -Body @{ target = 'graph'; status = 503; count = 1 }
        Get-MspGraphUser -Session $script:graph -UserPrincipalName 'user1@acme.example' | Should -Not -BeNullOrEmpty
    }
    It 'reports a missing permission by status and route, not by body or token' {
        Open-Graph
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ graph_permissions = @('Directory.Read.All') }
        Get-MspGraphUser -Session $script:graph -UserPrincipalName 'user1@acme.example' | Should -Not -BeNullOrEmpty    # positive control: read permission is enough to read
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ graph_permissions = @() }
        $message = try { Get-MspGraphUser -Session $script:graph -UserPrincipalName 'user1@acme.example'; '' } catch { $_.Exception.Message }
        $message | Should -BeLike '*403*'
        $message | Should -Not -Match 'insufficient|Authorization_RequestDenied|Bearer'
    }
}
