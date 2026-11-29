#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# User onboarding and offboarding through Microsoft Graph: the refusals, the completion report that trusts only a read back, rollback, and 40 seeded random tenants checked against the Python oracle
# (tests/msp_oracle_lifecycle.py), which reads the same rules file and shares no code with the module or the stand-in. Every refusal runs a positive control first.

BeforeAll {
    . $PSScriptRoot/TestHelpers.ps1
    Import-Module (Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1') -Force
    $script:s = Open-MspStandIn
    $script:G = @{ All = '7a3c5e10-0001-4c00-8000-000000000001'; Help = '7a3c5e10-0001-4c00-8000-000000000002'; Sales = '7a3c5e10-0001-4c00-8000-000000000003'
        Contr = '7a3c5e10-0001-4c00-8000-000000000004'; Keep = '7a3c5e10-0001-4c00-8000-000000000005'; Dyn = '7a3c5e10-0001-4c00-8000-000000000006' }
    $script:SKU_A = '11111111-aaaa-4aaa-8aaa-000000000001'
    $script:SKU_B = '22222222-bbbb-4bbb-8bbb-000000000002'
    $script:BOSS = 'b0000000-0000-4000-8000-000000000001'
    $script:TARGET = 't0000000-0000-4000-8000-000000000001'
    $script:pw = Get-MspTestSecureString -Text 'Xy-12345-placeholder'

    function Get-TenantSpec([hashtable]$Over = @{}) {
        $t = @{
            skus = @(@{ skuId = $script:SKU_A; partNumber = 'O365_BUSINESS_PREMIUM'; enabled = 5; grantsMailbox = $true }, @{ skuId = $script:SKU_B; partNumber = 'POWER_BI_PRO'; enabled = 3 })
            groups = @(@{ id = $script:G.All; name = 'All staff' }, @{ id = $script:G.Help; name = 'Helpdesk' }, @{ id = $script:G.Sales; name = 'Sales' }, @{ id = $script:G.Contr; name = 'Contractors' },
                @{ id = $script:G.Keep; name = 'Legal hold' })
            users = @(@{ id = $script:BOSS; upn = 'boss@acme.example'; usageLocation = 'US' })
        }
        foreach ($k in $Over.Keys) { $t[$k] = $Over[$k] }
        $t
    }
    function Open-Tenant([hashtable]$Tenant) {
        Send-MspSeed -StandIn $script:s -World @{ graph = $Tenant }
        $script:graph = Get-MspTestGraphSession -StandIn $script:s
    }
    function Get-Graph { (Get-MspStandInState -StandIn $script:s).graph }
    function Get-GraphUser([string]$Upn) { $g = Get-Graph; $g.users.PSObject.Properties.Value | Where-Object { $_.upn -ieq $Upn } | Select-Object -First 1 }
    function Get-WriteCount { @((Get-Graph).writes).Count }
    function Add-Technician([hashtable]$Extra = @{}) {
        $args2 = @{ Session = $script:graph; UserPrincipalName = 'ada@acme.example'; DisplayName = 'Ada Reyes'; Role = 'technician'; InitialPassword = $script:pw }
        foreach ($k in $Extra.Keys) { $args2[$k] = $Extra[$k] }
        Invoke-MspUserOnboarding @args2
    }
    function Get-KeyList($Obj) { @($Obj.PSObject.Properties | ForEach-Object { $_.Name }) }
    function Join-PairText($Rows) { (@($Rows) | ForEach-Object { '{0}:{1}' -f $_.Name, $_.Status }) -join '|' }
    function Join-OraclePairText($Rows) { (@($Rows) | ForEach-Object { '{0}:{1}' -f $_[0], $_[1] }) -join '|' }
}

AfterAll { Close-MspStandIn -StandIn $script:s }

Describe 'Invoke-MspUserOnboarding' {
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }

    It 'creates the user, assigns the role licence and groups, sets the manager, and reports every fact as read back' {
        Open-Tenant (Get-TenantSpec)
        $r = Add-Technician @{ ManagerUserPrincipalName = 'boss@acme.example' }
        $r.Outcome | Should -Be 'Complete'
        $r.Reason | Should -Be 'verified'
        (Join-PairText $r.Steps) | Should -Be "create-user:Done|assign-licenses:Done|add-group:$($script:G.All):Done|add-group:$($script:G.Help):Done|set-manager:Done"
        @($r.Facts | Where-Object Status -NE 'Verified') | Should -HaveCount 0
        @($r.Facts.Name) | Should -Contain 'licence:O365_BUSINESS_PREMIUM'
        $u = Get-GraphUser 'ada@acme.example'
        $u.enabled | Should -BeTrue
        $u.usageLocation | Should -Be 'US'
        @($u.groups | Sort-Object) | Should -Be @($script:G.All, $script:G.Help | Sort-Object)
        $u.manager | Should -Be $script:BOSS
        (Get-KeyList $u.direct) | Should -Be @($script:SKU_A)
    }
    It 'never puts the password in a result, a step or a log' {
        Open-Tenant (Get-TenantSpec)
        $log = Join-Path ([System.IO.Path]::GetTempPath()) "msp-onboard-$([guid]::NewGuid().ToString('N')).jsonl"
        try {
            $r = Add-Technician @{ RunLog = $log }
            ($r | ConvertTo-Json -Depth 8) | Should -Not -Match 'Xy-12345-placeholder'
            (Get-Content -LiteralPath $log -Raw) | Should -Not -Match 'Xy-12345-placeholder'
            (Get-Content -LiteralPath $log -Raw) | Should -Not -Match $script:s.Info.graph_token
            $rec = (Get-Content -LiteralPath $log -Raw | ConvertFrom-Json)
            $rec.kind | Should -Be 'onboarding'
            $rec.result | Should -Be 'success'
            $rec.target | Should -Be 'ada@acme.example'
        }
        finally { Remove-Item -LiteralPath $log -Force -ErrorAction SilentlyContinue }
        # the write the stand-in recorded for the create carries no password either
        ((Get-Graph).writes | ConvertTo-Json -Depth 6) | Should -Not -Match 'Xy-12345-placeholder'
    }
    It 'reads accountEnabled and the licences with $select, because a plain read does not return them' {
        Open-Tenant (Get-TenantSpec)
        $null = Add-Technician
        $reads = @((Get-MspStandInState -StandIn $script:s).graph_requests | Where-Object { $_.method -eq 'GET' -and $_.path -like '*/users/*' -and (Get-KeyList $_.query) -contains '$select' })
        $reads.Count | Should -BeGreaterThan 0
        ($reads | Select-Object -First 1).query.'$select' | Should -BeLike '*accountEnabled*assignedLicenses*'
    }
    It 'reports a group add that was answered 204 and did not take effect as Incomplete, not done' {
        Open-Tenant (Get-TenantSpec @{ lossyGroups = @($script:G.Help) })
        $r = Add-Technician
        (Join-PairText $r.Steps) | Should -BeLike "*add-group:$($script:G.Help):Done*"
        $r.Outcome | Should -Be 'Incomplete'
        ($r.Facts | Where-Object Name -EQ "group:$($script:G.Help)").Status | Should -Be 'Mismatch'
        ($r.Facts | Where-Object Name -EQ "group:$($script:G.All)").Status | Should -Be 'Verified'
        $r.Reason | Should -Be "facts:group:$($script:G.Help)"
        $r.Checks | Should -Be 3
    }
    It 'is Unreadable and never Complete when the read back is refused, even though every write was answered' {
        Open-Tenant (Get-TenantSpec)
        (Add-Technician).Outcome | Should -Be 'Complete'                      # positive control: with read permission the same run is Complete
        $writeOnly = @('User.Create', 'LicenseAssignment.ReadWrite.All', 'GroupMember.ReadWrite.All', 'User.ReadWrite.All', 'LicenseAssignment.Read.All', 'MailboxSettings.Read')
        Open-Tenant (Get-TenantSpec @{ permissions = $writeOnly })                # no permission to list a user's groups
        $m = Add-Technician
        (Join-PairText $m.Steps) | Should -Be "create-user:Done|assign-licenses:Done|add-group:$($script:G.All):Done|add-group:$($script:G.Help):Done"
        $m.Outcome | Should -Be 'Incomplete'
        $m.Reason | Should -Be 'facts:read-back'
        @($m.Facts) | Should -HaveCount 1
        $m.Facts[0].Status | Should -Be 'Unreadable'
        $m.Facts[0].Observed | Should -BeLike '*403*'
    }
    It 'refuses <why> and changes nothing, and the same request without the defect works' -ForEach @(
        @{ why = 'an unknown role'; extra = @{ Role = 'wizard' }; reason = 'unknown-role'; tenant = @{} }
        @{ why = 'a usage location that is not two letters'; extra = @{ UsageLocation = 'USA' }; reason = 'bad-usage-location'; tenant = @{} }
        @{ why = 'a user that already exists'; extra = @{}; reason = 'already-exists'; tenant = @{ users = @(@{ id = 'b0000000-0000-4000-8000-000000000001'; upn = 'boss@acme.example'; usageLocation = 'US' }, @{ id = 'e0000000-0000-4000-8000-000000000002'; upn = 'ADA@acme.example' }) } }
        @{ why = 'a manager that does not exist'; extra = @{ ManagerUserPrincipalName = 'ghost@acme.example' }; reason = 'manager-not-found'; tenant = @{} }
        @{ why = 'a licence the tenant does not have'; extra = @{}; reason = 'unknown-sku:O365_BUSINESS_PREMIUM'; tenant = @{ skus = @(@{ skuId = '33333333-cccc-4ccc-8ccc-000000000003'; partNumber = 'OTHER'; enabled = 1 }) } }
        @{ why = 'a licence with no free unit'; extra = @{}; reason = 'no-free-licence:O365_BUSINESS_PREMIUM'; tenant = @{ skus = @(@{ skuId = '11111111-aaaa-4aaa-8aaa-000000000001'; partNumber = 'O365_BUSINESS_PREMIUM'; enabled = 0 }) } }
        @{ why = 'a licence whose subscription is suspended'; extra = @{}; reason = 'unknown-sku:O365_BUSINESS_PREMIUM'; tenant = @{ skus = @(@{ skuId = '11111111-aaaa-4aaa-8aaa-000000000001'; partNumber = 'O365_BUSINESS_PREMIUM'; enabled = 5; capabilityStatus = 'Suspended' }) } }
        @{ why = 'a licence whose subscription is suspended'; extra = @{}; reason = 'unknown-sku:O365_BUSINESS_PREMIUM'; tenant = @{ skus = @(@{ skuId = '11111111-aaaa-4aaa-8aaa-000000000001'; partNumber = 'O365_BUSINESS_PREMIUM'; enabled = 5; capabilityStatus = 'Suspended' }) } }
        @{ why = 'a licence that does not apply to users'; extra = @{}; reason = 'unknown-sku:O365_BUSINESS_PREMIUM'; tenant = @{ skus = @(@{ skuId = '11111111-aaaa-4aaa-8aaa-000000000001'; partNumber = 'O365_BUSINESS_PREMIUM'; enabled = 5; appliesTo = 'Company' }) } }
    ) {
        Open-Tenant (Get-TenantSpec)
        (Add-Technician).Outcome | Should -Be 'Complete'                      # positive control
        Open-Tenant (Get-TenantSpec $tenant)
        $r = Add-Technician $extra
        $r.Outcome | Should -Be 'Refused'
        $r.Reason | Should -Be $reason
        @($r.Steps) | Should -HaveCount 0
        Get-WriteCount | Should -Be 0
    }
    It 'under -WhatIf reads, plans and writes nothing' {
        Open-Tenant (Get-TenantSpec)
        $r = Add-Technician @{ ManagerUserPrincipalName = 'boss@acme.example'; WhatIf = $true }
        $r.Outcome | Should -Be 'WhatIf'
        (Join-PairText $r.Steps) | Should -Be "create-user:WhatIf|assign-licenses:WhatIf|add-group:$($script:G.All):WhatIf|add-group:$($script:G.Help):WhatIf|set-manager:WhatIf"
        Get-WriteCount | Should -Be 0
        Get-GraphUser 'ada@acme.example' | Should -BeNullOrEmpty
        (Add-Technician).Outcome | Should -Be 'Complete'                      # the same call without -WhatIf writes
        Get-WriteCount | Should -BeGreaterThan 0
    }
    It 'stops at the first failed step, leaves the rest NotRun, and keeps what it did unless -RollbackOnFailure is set' {
        Open-Tenant (Get-TenantSpec @{ groups = @(@{ id = $script:G.All; name = 'All staff'; dynamic = $true }, @{ id = $script:G.Help; name = 'Helpdesk' }) })
        $r = Add-Technician
        $r.Outcome | Should -Be 'Failed'
        $r.Reason | Should -Be "step:add-group:$($script:G.All)"
        (Join-PairText $r.Steps) | Should -Be "create-user:Done|assign-licenses:Done|add-group:$($script:G.All):Failed|add-group:$($script:G.Help):NotRun"
        @($r.Facts) | Should -HaveCount 0
        $r.Steps[2].Detail | Should -BeLike '*400*'
        (Get-GraphUser 'ada@acme.example').enabled | Should -BeTrue
        @((Get-GraphUser 'ada@acme.example').direct.PSObject.Properties | ForEach-Object { $_.Name }) | Should -Be @($script:SKU_A)
    }
    It 'with -RollbackOnFailure undoes the changes it made: no licence, no group, sign in blocked, and says so' {
        Open-Tenant (Get-TenantSpec @{ groups = @(@{ id = $script:G.All; name = 'All staff' }, @{ id = $script:G.Help; name = 'Helpdesk'; dynamic = $true }) })
        $r = Add-Technician @{ RollbackOnFailure = $true }
        $r.Outcome | Should -Be 'Failed'
        $r.RolledBack.Outcome | Should -Be 'Complete'
        (Join-PairText $r.RolledBack.Steps) | Should -Be "remove-group:$($script:G.All):Done|remove-licenses:Done|block-sign-in:Done"
        $u = Get-GraphUser 'ada@acme.example'
        $u.enabled | Should -BeFalse
        (Get-KeyList $u.direct) | Should -HaveCount 0
        @($u.groups) | Should -HaveCount 0
        (Get-Graph).skus.($script:SKU_A).consumed | Should -Be 0
    }
    It 'asks again for the mailbox when it appears late, and says it is not readable when it never does' {
        Open-Tenant (Get-TenantSpec @{ mailboxDelay = 1 })
        $r = Add-Technician
        $r.Outcome | Should -Be 'Complete'
        $r.Checks | Should -Be 2
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 1 -Exactly -ParameterFilter { $Seconds -eq 5 }
        Open-Tenant (Get-TenantSpec @{ mailboxDelay = 9 })
        $never = Add-Technician
        $never.Outcome | Should -Be 'Incomplete'
        $never.Checks | Should -Be 3
        ($never.Facts | Where-Object Name -EQ 'mailbox').Status | Should -Be 'Mismatch'
    }
    It 'respects a 429 from Graph: the wait is what Retry-After says' {
        Open-Tenant (Get-TenantSpec)
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/fault' -Body @{ target = 'graph'; status = 429; headers = @{ 'Retry-After' = '3' }; count = 1 }
        (Add-Technician).Outcome | Should -Be 'Complete'
        Should -Invoke -ModuleName MspAutomation Wait-MspInterval -Times 1 -Exactly -ParameterFilter { $Seconds -eq 3 }
    }
    It 'reports a missing permission as a failed step with the status only' {
        Open-Tenant (Get-TenantSpec @{ permissions = @('Directory.Read.All', 'LicenseAssignment.Read.All') })
        $r = Add-Technician
        $r.Outcome | Should -Be 'Failed'
        $r.Steps[0].Status | Should -Be 'Failed'
        $r.Steps[0].Detail | Should -BeLike '*403*'
        $r.Steps[0].Detail | Should -Not -Match 'Authorization_RequestDenied|insufficient'
        (Join-PairText $r.Steps) | Should -BeLike 'create-user:Failed|assign-licenses:NotRun*'
    }
}

Describe 'Undo-MspUserOnboarding' {
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }
    It 'removes what the onboarding added, blocks the account and says the manager stays' {
        Open-Tenant (Get-TenantSpec)
        $on = Add-Technician @{ ManagerUserPrincipalName = 'boss@acme.example' }
        $r = Undo-MspUserOnboarding -Session $script:graph -Result $on
        $r.Outcome | Should -Be 'Complete'
        (Join-PairText $r.Steps) | Should -Be "remove-group:$($script:G.Help):Done|remove-group:$($script:G.All):Done|remove-licenses:Done|block-sign-in:Done"
        $r.NotDone | Should -Contain 'manager-not-removable'
        @($r.Facts | Where-Object Status -NE 'Verified') | Should -HaveCount 0
        $u = Get-GraphUser 'ada@acme.example'
        $u | Should -Not -BeNullOrEmpty        # the account is blocked, never deleted
        $u.enabled | Should -BeFalse
    }
    It 'removes no licence when the onboarding added none' {
        Open-Tenant (Get-TenantSpec @{ groups = @(@{ id = $script:G.Contr; name = 'Contractors'; dynamic = $true }) })
        $failed = Invoke-MspUserOnboarding -Session $script:graph -UserPrincipalName 'con@acme.example' -DisplayName 'Con' -Role contractor -InitialPassword $script:pw
        $failed.Outcome | Should -Be 'Failed'
        $r = Undo-MspUserOnboarding -Session $script:graph -Result $failed
        (Join-PairText $r.Steps) | Should -Be 'block-sign-in:Done'
        $r.Outcome | Should -Be 'Complete'
    }
    It 'removes no licence when the onboarding added none' {
        Open-Tenant (Get-TenantSpec @{ groups = @(@{ id = $script:G.Contr; name = 'Contractors'; dynamic = $true }) })
        $failed = Invoke-MspUserOnboarding -Session $script:graph -UserPrincipalName 'con@acme.example' -DisplayName 'Con' -Role contractor -InitialPassword $script:pw
        $failed.Outcome | Should -Be 'Failed'
        $r = Undo-MspUserOnboarding -Session $script:graph -Result $failed
        (Join-PairText $r.Steps) | Should -Be 'block-sign-in:Done'
        $r.Outcome | Should -Be 'Complete'
    }
    It 'has nothing to undo for a refused onboarding (positive control: a real one has)' {
        Open-Tenant (Get-TenantSpec)
        $refused = Add-Technician @{ Role = 'wizard' }
        (Undo-MspUserOnboarding -Session $script:graph -Result $refused).Reason | Should -Be 'nothing-to-undo'
        $real = Add-Technician
        (Undo-MspUserOnboarding -Session $script:graph -Result $real).Outcome | Should -Be 'Complete'
    }
    It 'under -WhatIf changes nothing' {
        Open-Tenant (Get-TenantSpec)
        $on = Add-Technician
        $before = Get-WriteCount
        (Undo-MspUserOnboarding -Session $script:graph -Result $on -WhatIf).Outcome | Should -Be 'WhatIf'
        Get-WriteCount | Should -Be $before
    }
}

Describe 'Invoke-MspUserOffboarding' {
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }
    BeforeAll {
        function Get-LeaverSpec([hashtable]$Over = @{}) {
            $t = Get-TenantSpec @{
                groups = @(@{ id = $script:G.All; name = 'All staff'; members = @($script:TARGET) }, @{ id = $script:G.Help; name = 'Helpdesk'; members = @($script:TARGET) },
                    @{ id = $script:G.Keep; name = 'Legal hold'; members = @($script:TARGET) })
                users = @(@{ id = $script:BOSS; upn = 'boss@acme.example'; usageLocation = 'US' }, @{ id = 'c0000000-0000-4000-8000-000000000009'; upn = 'breakglass@acme.example'; usageLocation = 'US' },
                    @{ id = $script:TARGET; upn = 'target@acme.example'; usageLocation = 'US'; manager = $script:BOSS; licenses = @(@{ skuId = $script:SKU_A; disabledPlans = @('plan-1') }) })
            }
            foreach ($k in $Over.Keys) { $t[$k] = $Over[$k] }
            $t
        }
    }
    It 'blocks, revokes, removes the direct licence and the removable groups, and proves each from a fresh read' {
        Open-Tenant (Get-LeaverSpec)
        $r = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example'
        $r.Outcome | Should -Be 'Complete'
        (Join-PairText $r.Steps) | Should -Be "block-sign-in:Done|revoke-sessions:Done|remove-licenses:Done|remove-group:$($script:G.All):Done|remove-group:$($script:G.Help):Done"
        @($r.Facts | Where-Object Status -NE 'Verified') | Should -HaveCount 0
        @($r.Facts.Name) | Should -Contain 'sessions-revoked'
        $u = Get-GraphUser 'target@acme.example'
        $u.enabled | Should -BeFalse
        (Get-KeyList $u.direct) | Should -HaveCount 0
        @($u.groups) | Should -Be @($script:G.Keep)                          # the kept group is left alone
        $r.NotDone | Should -Contain "kept-group:$($script:G.Keep)"
        $r.NotDone | Should -Contain 'mailbox-conversion-not-done'
        $r.NotDone | Should -Contain 'manager-not-cleared'
        $r.Snapshot.DirectLicenses[0].disabledPlans | Should -Contain 'plan-1'
    }
    It 'saves the snapshot before changing anything, and a refused offboarding saves nothing' {
        Open-Tenant (Get-LeaverSpec)
        $file = Join-Path ([System.IO.Path]::GetTempPath()) "msp-snap-$([guid]::NewGuid().ToString('N')).json"
        try {
            $null = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'ghost@acme.example' -SnapshotPath $file
            Test-Path $file | Should -BeFalse
            $null = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example' -SnapshotPath $file
            $snap = Get-Content -LiteralPath $file -Raw | ConvertFrom-Json
            $snap.UserPrincipalName | Should -Be 'target@acme.example'
            $snap.AccountEnabled | Should -BeTrue
            @($snap.Groups).Count | Should -Be 3
        }
        finally { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
    }
    It 'refuses <why> and changes nothing, and the same call for the leaver works' -ForEach @(
        @{ why = 'a protected user'; key = 'breakglass@acme.example'; reason = 'protected-user' }
        @{ why = 'a protected user named in another case'; key = 'BreakGlass@Acme.Example'; reason = 'protected-user' }
        @{ why = 'a user that does not exist'; key = 'ghost@acme.example'; reason = 'not-found' }
    ) {
        Open-Tenant (Get-LeaverSpec)
        $r = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName $key
        $r.Outcome | Should -Be 'Refused'
        $r.Reason | Should -Be $reason
        Get-WriteCount | Should -Be 0
        (Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example').Outcome | Should -Be 'Complete'
    }
    It 'refuses a protected user named by id as well as by name' {
        Open-Tenant (Get-LeaverSpec)
        $r = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'c0000000-0000-4000-8000-000000000009'
        $r.Outcome | Should -Be 'Refused'
        $r.Reason | Should -Be 'protected-user'
        Get-WriteCount | Should -Be 0
    }
    It 'does not report sessions revoked when Graph answered 200 and the valid-from time did not move' {
        Open-Tenant (Get-LeaverSpec @{ lossyRevoke = $true })
        $r = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example'
        ($r.Steps | Where-Object Name -EQ 'revoke-sessions').Status | Should -Be 'Done'
        ($r.Facts | Where-Object Name -EQ 'sessions-revoked').Status | Should -Be 'Mismatch'
        $r.Outcome | Should -Be 'Incomplete'
        $r.Reason | Should -Be 'facts:sessions-revoked'
        Open-Tenant (Get-LeaverSpec)
        (Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example').Outcome | Should -Be 'Complete'      # positive control
    }
    It 'refuses a protected user before it reads anything' {
        Open-Tenant (Get-LeaverSpec)
        $before = @((Get-MspStandInState -StandIn $script:s).graph_requests).Count
        (Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'breakglass@acme.example').Reason | Should -Be 'protected-user'
        @((Get-MspStandInState -StandIn $script:s).graph_requests).Count | Should -Be $before
    }
    It 'refuses a protected user before it reads anything' {
        Open-Tenant (Get-LeaverSpec)
        $before = @((Get-MspStandInState -StandIn $script:s).graph_requests).Count
        (Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'breakglass@acme.example').Reason | Should -Be 'protected-user'
        @((Get-MspStandInState -StandIn $script:s).graph_requests).Count | Should -Be $before
    }
    It 'under -WhatIf reads and plans and writes nothing' {
        Open-Tenant (Get-LeaverSpec)
        $r = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example' -WhatIf
        $r.Outcome | Should -Be 'WhatIf'
        Get-WriteCount | Should -Be 0
        (Get-GraphUser 'target@acme.example').enabled | Should -BeTrue
    }
    It 'leaves a dynamic group alone, says so, and is Incomplete rather than Complete' {
        $t = Get-LeaverSpec
        $t.groups = @($t.groups) + @(@{ id = $script:G.Dyn; name = 'Dynamic'; dynamic = $true; members = @($script:TARGET) })
        Open-Tenant $t
        $r = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example'
        $r.Outcome | Should -Be 'Incomplete'
        $r.Reason | Should -Be 'dynamic-membership'
        ($r.Steps | Where-Object Name -EQ "remove-group:$($script:G.Dyn)").Status | Should -Be 'Skipped'
        $r.NotDone | Should -Contain "dynamic-membership:$($script:G.Dyn)"
        @((Get-GraphUser 'target@acme.example').groups) | Should -Contain $script:G.Dyn
    }
    It 'sees an inherited licence go only after the group membership goes' {
        $t = Get-LeaverSpec
        $t.groups = @(@{ id = $script:G.All; name = 'All staff'; members = @($script:TARGET); licenses = @($script:SKU_B) }) + @($t.groups | Where-Object { $_.id -ne $script:G.All })
        Open-Tenant $t
        $before = Get-GraphUser 'target@acme.example'
        @($before.effective) | Should -Contain $script:SKU_B
        $r = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example'
        $r.Outcome | Should -Be 'Complete'
        @($r.Facts.Name) | Should -Contain "inherited-licence-gone:$($script:SKU_B)"
        @((Get-GraphUser 'target@acme.example').effective) | Should -HaveCount 0
    }
    It 'stops at a failed step: a token that cannot revoke sessions leaves the account blocked and the rest NotRun' {
        Open-Tenant (Get-LeaverSpec @{ permissions = @('User.ReadWrite.All', 'Directory.Read.All', 'User.EnableDisableAccount.All', 'User.Read.All', 'LicenseAssignment.Read.All', 'GroupMember.Read.All') })
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ graph_permissions = @('User.EnableDisableAccount.All', 'User.Read.All', 'Directory.Read.All') }
        $r = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example'
        $r.Outcome | Should -Be 'Failed'
        (Join-PairText $r.Steps) | Should -BeLike 'block-sign-in:Done|revoke-sessions:Failed|remove-licenses:NotRun*'
        (Get-GraphUser 'target@acme.example').enabled | Should -BeFalse
        @($r.Facts) | Should -HaveCount 0
    }
    It 'is already offboarded when there is nothing left to do, and writes nothing' {
        $t = Get-LeaverSpec
        $t.users = @($t.users | Where-Object { $_.id -ne $script:TARGET }) + @(@{ id = $script:TARGET; upn = 'target@acme.example'; usageLocation = 'US'; enabled = $false })
        $t.groups = @(@{ id = $script:G.Keep; name = 'Legal hold'; members = @($script:TARGET) })
        Open-Tenant $t
        $r = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example'
        $r.Outcome | Should -Be 'Complete'
        $r.Reason | Should -Be 'already-offboarded'
        Get-WriteCount | Should -Be 0
    }
}

Describe 'Undo-MspUserOffboarding' {
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }
    It 'puts the account, the licence with its disabled plans and the groups back from the snapshot' {
        Open-Tenant (Get-TenantSpec @{
                groups = @(@{ id = $script:G.All; name = 'All staff'; members = @($script:TARGET) }, @{ id = $script:G.Help; name = 'Helpdesk'; members = @($script:TARGET) })
                users = @(@{ id = $script:BOSS; upn = 'boss@acme.example'; usageLocation = 'US' }, @{ id = $script:TARGET; upn = 'target@acme.example'; usageLocation = 'US'; licenses = @(@{ skuId = $script:SKU_A; disabledPlans = @('plan-1') }) }) })
        $off = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example'
        $off.Outcome | Should -Be 'Complete'
        $r = Undo-MspUserOffboarding -Session $script:graph -Snapshot $off.Snapshot
        $r.Outcome | Should -Be 'Complete'
        (Join-PairText $r.Steps) | Should -Be "enable-account:Done|restore-licenses:Done|restore-group:$($script:G.All):Done|restore-group:$($script:G.Help):Done"
        $r.NotDone | Should -Contain 'sessions-revocation-not-undone'
        $u = Get-GraphUser 'target@acme.example'
        $u.enabled | Should -BeTrue
        (Get-KeyList $u.direct) | Should -Be @($script:SKU_A)
        @($u.direct.($script:SKU_A)) | Should -Be @('plan-1')
        @($u.groups | Sort-Object) | Should -Be @($script:G.All, $script:G.Help | Sort-Object)
    }
    It 'reads a snapshot saved to a file, and refuses one that is not version 1 (positive control: the real one works)' {
        Open-Tenant (Get-TenantSpec @{ users = @(@{ id = $script:BOSS; upn = 'boss@acme.example'; usageLocation = 'US' }, @{ id = $script:TARGET; upn = 'target@acme.example'; usageLocation = 'US'; licenses = @(@{ skuId = $script:SKU_A }) }) })
        $file = Join-Path ([System.IO.Path]::GetTempPath()) "msp-snap-$([guid]::NewGuid().ToString('N')).json"
        try {
            $null = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example' -SnapshotPath $file
            (Undo-MspUserOffboarding -Session $script:graph -SnapshotPath $file).Outcome | Should -Be 'Complete'
            $bad = Get-Content -LiteralPath $file -Raw | ConvertFrom-Json
            $bad.Version = 2
            (Undo-MspUserOffboarding -Session $script:graph -Snapshot $bad).Reason | Should -Be 'bad-snapshot'
        }
        finally { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
    }
    It 'does nothing the second time: what is already back is not added again' {
        Open-Tenant (Get-TenantSpec @{ groups = @(@{ id = $script:G.All; name = 'All staff'; members = @($script:TARGET) }); users = @(@{ id = $script:BOSS; upn = 'boss@acme.example'; usageLocation = 'US' }, @{ id = $script:TARGET; upn = 'target@acme.example'; usageLocation = 'US'; licenses = @(@{ skuId = $script:SKU_A }) }) })
        $off = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example'
        (Undo-MspUserOffboarding -Session $script:graph -Snapshot $off.Snapshot).Steps.Count | Should -Be 3
        $again = Undo-MspUserOffboarding -Session $script:graph -Snapshot $off.Snapshot
        $again.Outcome | Should -Be 'Complete'
        @($again.Steps) | Should -HaveCount 0
    }
    It 'does not try to add back a dynamic group the user is no longer in, and says so' {
        Open-Tenant (Get-TenantSpec @{ groups = @(@{ id = $script:G.All; name = 'All staff'; members = @($script:TARGET) }, @{ id = $script:G.Dyn; name = 'Dynamic'; dynamic = $true }); users = @(@{ id = $script:BOSS; upn = 'boss@acme.example'; usageLocation = 'US' }, @{ id = $script:TARGET; upn = 'target@acme.example'; usageLocation = 'US' }) })
        $off = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example'
        $snap = $off.Snapshot
        $snap.Groups = @($snap.Groups) + @([pscustomobject]@{ id = $script:G.Dyn; name = 'Dynamic'; dynamic = $true })
        $r = Undo-MspUserOffboarding -Session $script:graph -Snapshot $snap
        (Join-PairText $r.Steps) | Should -Not -BeLike '*restore-group:*Dyn*'
        $r.NotDone | Should -Contain "dynamic-membership:$($script:G.Dyn)"
        $r.Outcome | Should -Be 'Incomplete'
    }
    It 'does nothing the second time: what is already back is not added again' {
        Open-Tenant (Get-TenantSpec @{ groups = @(@{ id = $script:G.All; name = 'All staff'; members = @($script:TARGET) }); users = @(@{ id = $script:BOSS; upn = 'boss@acme.example'; usageLocation = 'US' }, @{ id = $script:TARGET; upn = 'target@acme.example'; usageLocation = 'US'; licenses = @(@{ skuId = $script:SKU_A }) }) })
        $off = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example'
        (Undo-MspUserOffboarding -Session $script:graph -Snapshot $off.Snapshot).Steps.Count | Should -Be 3
        $again = Undo-MspUserOffboarding -Session $script:graph -Snapshot $off.Snapshot
        $again.Outcome | Should -Be 'Complete'
        @($again.Steps) | Should -HaveCount 0
    }
    It 'does not try to add back a dynamic group the user is no longer in, and says so' {
        Open-Tenant (Get-TenantSpec @{ groups = @(@{ id = $script:G.All; name = 'All staff'; members = @($script:TARGET) }, @{ id = $script:G.Dyn; name = 'Dynamic'; dynamic = $true }); users = @(@{ id = $script:BOSS; upn = 'boss@acme.example'; usageLocation = 'US' }, @{ id = $script:TARGET; upn = 'target@acme.example'; usageLocation = 'US' }) })
        $off = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example'
        $snap = $off.Snapshot
        $snap.Groups = @($snap.Groups) + @([pscustomobject]@{ id = $script:G.Dyn; name = 'Dynamic'; dynamic = $true })
        $r = Undo-MspUserOffboarding -Session $script:graph -Snapshot $snap
        (Join-PairText $r.Steps) | Should -Not -BeLike '*restore-group:*Dyn*'
        $r.NotDone | Should -Contain "dynamic-membership:$($script:G.Dyn)"
        $r.Outcome | Should -Be 'Incomplete'
    }
    It 'refuses a snapshot of a user that no longer exists' {
        Open-Tenant (Get-TenantSpec @{ users = @(@{ id = $script:BOSS; upn = 'boss@acme.example'; usageLocation = 'US' }, @{ id = $script:TARGET; upn = 'target@acme.example'; usageLocation = 'US'; licenses = @(@{ skuId = $script:SKU_A }) }) })
        $off = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example'
        (Undo-MspUserOffboarding -Session $script:graph -Snapshot $off.Snapshot).Outcome | Should -Be 'Complete'                      # positive control
        Open-Tenant (Get-TenantSpec)
        $gone = Undo-MspUserOffboarding -Session $script:graph -Snapshot $off.Snapshot
        $gone.Outcome | Should -Be 'Refused'
        $gone.Reason | Should -Be 'not-found'
        Get-WriteCount | Should -Be 0
    }
    It 'under -WhatIf changes nothing' {
        Open-Tenant (Get-TenantSpec @{ users = @(@{ id = $script:BOSS; upn = 'boss@acme.example'; usageLocation = 'US' }, @{ id = $script:TARGET; upn = 'target@acme.example'; usageLocation = 'US'; licenses = @(@{ skuId = $script:SKU_A }) }) })
        $off = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName 'target@acme.example'
        $before = Get-WriteCount
        (Undo-MspUserOffboarding -Session $script:graph -Snapshot $off.Snapshot -WhatIf).Outcome | Should -Be 'WhatIf'
        Get-WriteCount | Should -Be $before
        (Get-GraphUser 'target@acme.example').enabled | Should -BeFalse
    }
}

Describe 'Seeded random tenants against the Python oracle' {
    BeforeAll {
        $script:seen = [System.Collections.Generic.HashSet[string]]::new()
        function Get-RandomTenant([System.Random]$Rnd, [switch]$Leaver) {
            function Pick($items) { $items[$Rnd.Next(0, $items.Count)] }
            $skus = @(
                @{ skuId = $script:SKU_A; partNumber = 'O365_BUSINESS_PREMIUM'; enabled = (Pick @(0, 1, 2, 5)); grantsMailbox = ($Rnd.Next(0, 10) -lt 8); appliesTo = $(if ($Rnd.Next(0, 20) -eq 0) { 'Company' } else { 'User' }) }
                @{ skuId = $script:SKU_B; partNumber = 'POWER_BI_PRO'; enabled = (Pick @(0, 1, 3)); capabilityStatus = $(if ($Rnd.Next(0, 15) -eq 0) { 'Suspended' } else { 'Enabled' }) }
            )
            $groups = foreach ($key in 'All', 'Help', 'Sales', 'Contr', 'Keep', 'Dyn') {
                if ($Rnd.Next(0, 100) -lt 12 -and -not $Leaver) { continue }
                $g = @{ id = $script:G[$key]; name = $key; dynamic = ($Rnd.Next(0, 100) -lt 12) }
                if ($Rnd.Next(0, 100) -lt 25) { $g.licenses = @(Pick @($script:SKU_A, $script:SKU_B)) }
                $g.members = @()
                $g
            }
            $users = [System.Collections.Generic.List[object]]::new()
            $users.Add(@{ id = $script:BOSS; upn = 'boss@acme.example'; usageLocation = 'US' })
            $users.Add(@{ id = 'c0000000-0000-4000-8000-000000000009'; upn = 'breakglass@acme.example'; usageLocation = 'US' })
            foreach ($i in 1..($Rnd.Next(0, 3))) {
                $u = @{ id = ('d0000000-0000-4000-8000-{0:d12}' -f $i); upn = "other$i@acme.example"; usageLocation = 'US'; licenses = @() }
                if ($Rnd.Next(0, 2) -eq 0) { $u.licenses = @(@{ skuId = $script:SKU_A }) }
                $users.Add($u)
                foreach ($g in $groups) { if ($Rnd.Next(0, 3) -eq 0) { $g.members += $u.id } }
            }
            if ($Leaver) {
                $t = @{ id = $script:TARGET; upn = 'target@acme.example'; enabled = ($Rnd.Next(0, 100) -lt 80); usageLocation = (Pick @('US', 'US', 'US', $null)); licenses = @(); sessionsValidFrom = '2026-01-01T00:00:00Z' }
                if ($Rnd.Next(0, 100) -lt 70) { $t.licenses += @{ skuId = $script:SKU_A; disabledPlans = @(Pick @(@(), @('plan-1'))) } }
                if ($Rnd.Next(0, 100) -lt 35) { $t.licenses += @{ skuId = $script:SKU_B } }
                if ($Rnd.Next(0, 100) -lt 50) { $t.manager = $script:BOSS }
                $users.Add($t)
                foreach ($g in $groups) { if ($Rnd.Next(0, 100) -lt 55) { $g.members += $script:TARGET } }
                foreach ($sku in $skus) { $sku.enabled = [math]::Max($sku.enabled, $(if ($Rnd.Next(0, 4) -eq 0) { 1 } else { 6 })) }
                if ($Rnd.Next(0, 100) -lt 12) {      # a leaver who was offboarded already: blocked, no licence, no group but the kept one
                    $t.enabled = $false
                    $t.licenses = @()
                    foreach ($g in $groups) { $g.licenses = @(); $g.members = @($g.members | Where-Object { $_ -ne $script:TARGET -or $g.id -eq $script:G.Keep }) }
                }
            }
            @{ skus = $skus; groups = @($groups); users = @($users); domains = @('acme.example'); mailboxDelay = (Pick @(0, 0, 1, 2, 4)) }
        }
        function Get-StateText($Users, $Consumed, [switch]$Oracle) {
            $rows = foreach ($u in $Users) {
                if ($Oracle) { '{0}|{1}|{2}|{3}|{4}|{5}|{6}' -f $u.Name, $u.Value.enabled, $u.Value.location, (@($u.Value.direct) -join ','), (@($u.Value.effective) -join ','), (@($u.Value.groups) -join ','), $u.Value.manager }
                else { '{0}|{1}|{2}|{3}|{4}|{5}|{6}' -f $u.Value.upn.ToLowerInvariant(), $u.Value.enabled, $u.Value.usageLocation, (@(Get-KeyList $u.Value.direct | Sort-Object) -join ','), (@($u.Value.effective) -join ','), (@($u.Value.groups) -join ','), $u.Value.manager }
            }
            $c = foreach ($k in $Consumed.PSObject.Properties) { if ($Oracle) { "$($k.Name)=$($k.Value)" } else { "$($k.Name)=$($k.Value.consumed)" } }
            (@($rows | Sort-Object) -join "`n") + "`n--`n" + (@($c | Sort-Object) -join ',')
        }
        function Get-FinalText($Final, [switch]$Oracle) {
            if ($Oracle) { Get-StateText -Users @($Final.users.PSObject.Properties) -Consumed $Final.consumed -Oracle }
            else { Get-StateText -Users @($Final.users.PSObject.Properties) -Consumed $Final.skus }
        }
    }
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }

    It 'onboarding seed <seed>: outcome, reason, steps, facts, checks, rollback and the final tenant match the oracle' -ForEach (1..40 | ForEach-Object { @{ seed = $_ } }) {
        $rnd = [System.Random]::new($seed + 5000)
        $tenant = Get-RandomTenant -Rnd $rnd
        $role = @('technician', 'sales', 'contractor', 'technician', 'Sales', 'wizard')[$rnd.Next(0, 6)]
        $domain = if ($rnd.Next(0, 10) -eq 0) { 'other.example' } else { 'acme.example' }
        $upn = if ($rnd.Next(0, 10) -eq 0) { 'BOSS@acme.example' } else { "new$seed@$domain" }
        $manager = @($null, 'boss@acme.example', 'ghost@acme.example', $script:BOSS, 'boss@acme.example')[$rnd.Next(0, 5)]
        $location = @($null, $null, 'US', 'ph', 'USA', '1x')[$rnd.Next(0, 6)]
        $rollback = ($rnd.Next(0, 2) -eq 0)
        $request = @{ upn = $upn; displayName = 'New Person'; role = $role; manager = $manager; usageLocation = $location; rollback = $rollback }
        $want = Invoke-MspOracle -Kind onboard -World @{ tenant = $tenant; request = $request }

        Open-Tenant $tenant
        $p = @{ Session = $script:graph; UserPrincipalName = $upn; DisplayName = 'New Person'; Role = $role; InitialPassword = $script:pw }
        if ($manager) { $p.ManagerUserPrincipalName = $manager }
        if ($location) { $p.UsageLocation = $location }
        if ($rollback) { $p.RollbackOnFailure = $true }
        $got = Invoke-MspUserOnboarding @p

        $got.Outcome | Should -BeExactly $want.outcome -Because "seed $seed"
        $got.Reason | Should -BeExactly $want.reason -Because "seed $seed"
        (Join-PairText $got.Steps) | Should -BeExactly (Join-OraclePairText $want.steps)
        (Join-PairText $got.Facts) | Should -BeExactly (Join-OraclePairText $want.facts)
        $got.Checks | Should -Be $want.checks
        if ($want.rolledBack) {
            $got.RolledBack.Outcome | Should -BeExactly $want.rolledBack.outcome
            $got.RolledBack.Reason | Should -BeExactly $want.rolledBack.reason
            (Join-PairText $got.RolledBack.Steps) | Should -BeExactly (Join-OraclePairText $want.rolledBack.steps)
            (Join-PairText $got.RolledBack.Facts) | Should -BeExactly (Join-OraclePairText $want.rolledBack.facts)
        }
        else { $got.RolledBack | Should -BeNullOrEmpty }
        (Get-FinalText (Get-Graph)) | Should -BeExactly (Get-FinalText $want.final -Oracle)
        $null = $script:seen.Add("on:$($got.Outcome)")
        if ($got.Outcome -eq 'Refused') { $null = $script:seen.Add("on-refused:$($got.Reason -replace ':.*$', '')") }
        if ($want.rolledBack) { $null = $script:seen.Add('on:rolledback') }
        if ($got.Outcome -eq 'Incomplete') { $null = $script:seen.Add('on:incomplete') }
    }
    It 'the 40 onboarding worlds reached every outcome and the refusals, a rollback and an unreadable mailbox (so the comparison is not vacuous)' {
        $needed = 'on:Complete', 'on:Failed', 'on:Refused', 'on:Incomplete', 'on:rolledback', 'on-refused:unknown-role', 'on-refused:already-exists', 'on-refused:no-free-licence', 'on-refused:manager-not-found'
        $missing = @($needed | Where-Object { -not $script:seen.Contains($_) })
        $missing | Should -HaveCount 0 -Because "these were never produced: $($missing -join ', ')"
    }

    It 'offboarding seed <seed>: outcome, reason, steps, facts, notes, checks and the tenant match the oracle, and so does the undo from the snapshot' -ForEach (1..40 | ForEach-Object { @{ seed = $_ } }) {
        $rnd = [System.Random]::new($seed + 9000)
        $tenant = Get-RandomTenant -Rnd $rnd -Leaver
        $key = @('target@acme.example', 'TARGET@acme.example', $script:TARGET, 'ghost@acme.example', 'breakglass@acme.example', 'target@acme.example', 'target@acme.example')[$rnd.Next(0, 7)]
        $world = @{ tenant = $tenant; request = @{ upn = $key } }
        $wantOff = Invoke-MspOracle -Kind offboard -World $world
        $wantBoth = Invoke-MspOracle -Kind undo-offboard -World $world

        Open-Tenant $tenant
        $got = Invoke-MspUserOffboarding -Session $script:graph -UserPrincipalName $key
        $got.Outcome | Should -BeExactly $wantOff.outcome -Because "seed $seed"
        $got.Reason | Should -BeExactly $wantOff.reason -Because "seed $seed"
        (Join-PairText $got.Steps) | Should -BeExactly (Join-OraclePairText $wantOff.steps)
        (Join-PairText $got.Facts) | Should -BeExactly (Join-OraclePairText $wantOff.facts)
        (@($got.NotDone) -join '|') | Should -BeExactly (@($wantOff.notDone) -join '|')
        $got.Checks | Should -Be $wantOff.checks
        (Get-FinalText (Get-Graph)) | Should -BeExactly (Get-FinalText $wantOff.final -Oracle)
        $null = $script:seen.Add("off:$($got.Outcome)")
        if ($got.Reason -ne 'verified') { $null = $script:seen.Add("off-reason:$($got.Reason -replace ':.*$', '')") }

        if ($got.Outcome -ne 'Refused') {
            $undo = Undo-MspUserOffboarding -Session $script:graph -Snapshot $got.Snapshot
            $u = $wantBoth.undo
            $undo.Outcome | Should -BeExactly $u.outcome -Because "undo, seed $seed"
            $undo.Reason | Should -BeExactly $u.reason
            (Join-PairText $undo.Steps) | Should -BeExactly (Join-OraclePairText $u.steps)
            (Join-PairText $undo.Facts) | Should -BeExactly (Join-OraclePairText $u.facts)
            $undo.Checks | Should -Be $u.checks
            (Get-FinalText (Get-Graph)) | Should -BeExactly (Get-FinalText $u.final -Oracle)
            $null = $script:seen.Add("undo:$($undo.Outcome)")
        }
    }
    It 'the 40 offboarding worlds reached every outcome, the refusals, a dynamic group, an already offboarded user and undo that fails (so the comparison is not vacuous)' {
        $needed = 'off:Complete', 'off:Incomplete', 'off:Refused', 'off-reason:dynamic-membership', 'off-reason:already-offboarded', 'off-reason:protected-user', 'off-reason:not-found', 'undo:Complete'
        $missing = @($needed | Where-Object { -not $script:seen.Contains($_) })
        $missing | Should -HaveCount 0 -Because "these were never produced: $($missing -join ', ')"
    }
}

Describe 'The onboarding rules file' {
    BeforeAll {
        $script:rulesFile = Join-Path $PSScriptRoot '../MspAutomation/data/onboarding_rules.json'
        function Test-RulesLoad([scriptblock]$Edit) {
            $p = Get-Content -LiteralPath $script:rulesFile -Raw | ConvertFrom-Json -Depth 20
            & $Edit $p
            $f = Join-Path ([System.IO.Path]::GetTempPath()) "msp-rules-$([guid]::NewGuid().ToString('N')).json"
            try {
                Set-Content -LiteralPath $f -Value (ConvertTo-Json -InputObject $p -Depth 20) -Encoding utf8
                InModuleScope MspAutomation -Parameters @{ f = $f } { param($f) Get-MspDataFile -Name onboarding -Path $f }
            }
            finally { Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue }
        }
    }
    It 'loads the module file, and refuses <why> when it loads' -ForEach @(
        @{ why = 'a version other than 1'; edit = { param($p) $p.version = 2 }; message = '*version 1*' }
        @{ why = 'a usage location of three letters'; edit = { param($p) $p.defaultUsageLocation = 'USA' }; message = '*two letter*' }
        @{ why = 'no verify attempts'; edit = { param($p) $p.verifyAttempts = 0 }; message = '*verifyAttempts*' }
        @{ why = 'a delay over 600 seconds'; edit = { param($p) $p.verifyDelaySeconds = 601 }; message = '*verifyDelaySeconds*' }
        @{ why = 'no roles'; edit = { param($p) $p.roles = [pscustomobject]@{} }; message = '*no roles*' }
        @{ why = 'a licence listed twice in a role'; edit = { param($p) $p.roles.sales.licenses = @('POWER_BI_PRO', 'POWER_BI_PRO') }; message = '*lists a licence twice*' }
        @{ why = 'a licence that is blank'; edit = { param($p) $p.roles.sales.licenses = @('') }; message = '*not a skuPartNumber*' }
        @{ why = 'a mailbox flag that is not a boolean'; edit = { param($p) $p.roles.sales.mailbox = 'yes' }; message = '*mailbox true or false*' }
        @{ why = 'a group listed twice in a role'; edit = { param($p) $p.roles.technician.groups = @($p.roles.technician.groups[0], $p.roles.technician.groups[0]) }; message = '*lists a group twice*' }
        @{ why = 'a group with no id'; edit = { param($p) $p.roles.technician.groups[0].id = '' }; message = '*no id*' }
        @{ why = 'an offboarding step that does not exist'; edit = { param($p) $p.offboarding.steps = @('block-sign-in', 'nuke') }; message = '*is not one of*' }
        @{ why = 'an offboarding step twice'; edit = { param($p) $p.offboarding.steps = @('block-sign-in', 'block-sign-in') }; message = '*no step twice*' }
        @{ why = 'no offboarding steps'; edit = { param($p) $p.offboarding.steps = @() }; message = '*non-empty list*' }
        @{ why = 'a protected user that is not text'; edit = { param($p) $p.offboarding.protectedUsers = @(5) }; message = '*lists of text*' }
    ) {
        { Test-RulesLoad { param($p) $null = $p } } | Should -Not -Throw
        { Test-RulesLoad $edit } | Should -Throw $message
    }
}

Describe 'The run log of a lifecycle run' {
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }
    It 'records an Incomplete run as a failure with its reason, a Complete run as a success, a refusal as refused, and a WhatIf run not at all' {
        $log = Join-Path ([System.IO.Path]::GetTempPath()) "msp-lifecycle-$([guid]::NewGuid().ToString('N')).jsonl"
        try {
            Open-Tenant (Get-TenantSpec @{ lossyGroups = @($script:G.Help) })
            $null = Add-Technician @{ RunLog = $log }
            $null = Add-Technician @{ RunLog = $log; Role = 'wizard'; UserPrincipalName = 'zed@acme.example' }
            $null = Add-Technician @{ RunLog = $log; WhatIf = $true; UserPrincipalName = 'wi@acme.example' }
            Open-Tenant (Get-TenantSpec)
            $null = Add-Technician @{ RunLog = $log; UserPrincipalName = 'fine@acme.example' }
            $rows = @(Get-Content -LiteralPath $log | ForEach-Object { $_ | ConvertFrom-Json })
            @($rows | ForEach-Object { '{0}:{1}:{2}' -f $_.kind, $_.result, ($_.reason -replace ':.*$', '') }) | Should -Be @('onboarding:failure:facts', 'onboarding:refused:unknown-role', 'onboarding:success:verified')
            @($rows | ForEach-Object { $_.action } | Select-Object -Unique) | Should -Be @('onboard-user')
        }
        finally { Remove-Item -LiteralPath $log -Force -ErrorAction SilentlyContinue }
    }
}
