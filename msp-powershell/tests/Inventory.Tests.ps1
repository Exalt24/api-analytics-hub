#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# Inventory drift between NinjaOne devices and ConnectWise configurations: the report per client (missing, extra, duplicate, mismatch, unmapped, software drift), the fix that creates and updates the PSA
# side and trusts only a read back, its undo, and 50 seeded random estates checked against tests/msp_oracle_inventory.py. Every refusal runs a positive control first.

BeforeAll {
    . $PSScriptRoot/TestHelpers.ps1
    Import-Module (Join-Path $PSScriptRoot '../MspAutomation/MspAutomation.psd1') -Force
    $script:s = Open-MspStandIn
    $script:LOG = Join-Path ([System.IO.Path]::GetTempPath()) "msp-inventory-$([guid]::NewGuid().ToString('N')).jsonl"

    function Open-Estate([hashtable]$World) {
        $base = @{ devices = @(); configurations = @(); software = @{} }
        foreach ($k in $World.Keys) { $base[$k] = $World[$k] }
        Send-MspSeed -StandIn $script:s -World $base
        $script:ninja = Get-MspTestNinjaSession -StandIn $script:s
        $script:cw = Get-MspTestCwSession -StandIn $script:s
    }
    function Get-Estate { Get-MspStandInState -StandIn $script:s }
    function Get-OrdinalSorted($Items) { $a = [string[]]@($Items); [Array]::Sort($a, [StringComparer]::Ordinal); $a }
    function Invoke-Compare([hashtable]$Extra = @{}) {
        $p = @{ NinjaSession = $script:ninja; ConnectWiseSession = $script:cw }
        foreach ($k in $Extra.Keys) { $p[$k] = $Extra[$k] }
        Compare-MspInventory @p
    }
    function Get-DeviceSpec([int]$Id, [int]$Org = 1, [string]$Class = 'WINDOWS_SERVER', [string]$Status = 'APPROVED') {
        @{ id = $Id; name = "SRV-0$Id"; org = $Org; nodeClass = $Class; approvalStatus = $Status; uid = "uid-$Id" }
    }
    function Get-ConfigSpec([int]$Id, [string]$Name, [int]$Company = 5, [string]$Uid, [string]$OsType = 'Windows Server', [bool]$Active = $true, [int]$Type = 1) {
        $c = @{ id = $Id; name = $Name; company = $Company; typeId = $Type; active = $Active; fields = @{ osType = $OsType } }
        if ($Uid) { $c.deviceIdentifier = $Uid }
        $c
    }
}

AfterAll {
    Close-MspStandIn -StandIn $script:s
    Remove-Item -LiteralPath $script:LOG -Force -ErrorAction SilentlyContinue
}

Describe 'Compare-MspInventory' {
    It 'reports Ok, Missing, Mismatch, Extra, Duplicate and Unmapped, devices first and then the others by configuration id' {
        Open-Estate @{
            devices = @((Get-DeviceSpec 1), (Get-DeviceSpec 2), (Get-DeviceSpec 3), (Get-DeviceSpec 4 -Org 7), (Get-DeviceSpec 5))
            configurations = @(
                (Get-ConfigSpec 101 'SRV-01' -Uid 'uid-1'),
                (Get-ConfigSpec 102 'SRV-OLD-NAME' -Uid 'uid-3' -OsType 'Windows Workstation'),
                (Get-ConfigSpec 103 'SRV-05' -Uid 'uid-5'),
                (Get-ConfigSpec 104 'SRV-05 copy' -Uid 'uid-5'),
                (Get-ConfigSpec 105 'Retired box' -Uid 'uid-gone'),
                (Get-ConfigSpec 106 'Hand typed' -Company 6),
                (Get-ConfigSpec 107 'A printer' -Company 5 -Type 3),
                (Get-ConfigSpec 108 'Other client' -Company 8 -Uid 'uid-x')
            )
        }
        $rows = @(Invoke-Compare)
        (@($rows | ForEach-Object { '{0}:{1}' -f $_.Kind, $(if ($_.DeviceId) { "d$($_.DeviceId)" } else { "c$($_.ConfigurationId)" }) }) -join ' ') | Should -Be 'Ok:d1 Missing:d2 Mismatch:d3 Unmapped:d4 Ok:d5 Duplicate:c104 Extra:c105 Extra:c106'
        $row = $rows | Where-Object DeviceId -EQ 3
        @($row.Fields | ForEach-Object Field) | Should -Be @('name', 'osType')
        ($row.Fields | Where-Object Field -EQ 'name').Ninja | Should -Be 'SRV-03'
        ($row.Fields | Where-Object Field -EQ 'name').ConnectWise | Should -Be 'SRV-OLD-NAME'
        ($rows | Where-Object ConfigurationId -EQ 105).Reason | Should -Be 'unknown-device'
        ($rows | Where-Object ConfigurationId -EQ 106).Reason | Should -Be 'no-device-identifier'
        ($rows | Where-Object DeviceId -EQ 4).Reason | Should -Be 'no-company-mapping'
        $rows | Where-Object Client -EQ 'Acme Co' | Should -Not -BeNullOrEmpty
    }
    It 'matches on the exact uid, so a configuration that only looks the same is Missing and Extra' {
        Open-Estate @{ devices = @((Get-DeviceSpec 1)); configurations = @((Get-ConfigSpec 101 'SRV-01' -Uid 'uid-1')) }
        @(Invoke-Compare)[0].Kind | Should -Be 'Ok'                                                      # positive control
        Open-Estate @{ devices = @((Get-DeviceSpec 1)); configurations = @((Get-ConfigSpec 101 'SRV-01' -Uid 'UID-1')) }
        @((Invoke-Compare).Kind) | Should -Be @('Missing', 'Extra')
    }
    It 'maps node class, decommissioned status and a long name with the mapping file, and cuts the name at 100 characters' {
        $long = 'L' * 130
        Open-Estate @{ devices = @(@{ id = 1; name = $long; org = 1; nodeClass = 'mac'; approvalStatus = 'DECOMMISSIONED'; uid = 'uid-1' }); configurations = @((Get-ConfigSpec 101 ('L' * 100) -Uid 'uid-1' -OsType 'macOS' -Active $false)) }
        @(Invoke-Compare)[0].Kind | Should -Be 'Ok'
        Open-Estate @{ devices = @(@{ id = 1; name = $long; org = 1; nodeClass = 'ANDROID'; approvalStatus = 'APPROVED'; uid = 'uid-1' }); configurations = @((Get-ConfigSpec 101 ('L' * 100) -Uid 'uid-1' -OsType 'macOS' -Active $false)) }
        $r = @(Invoke-Compare)[0]
        @($r.Fields | ForEach-Object Field) | Should -Be @('osType', 'activeFlag')
        ($r.Fields | Where-Object Field -EQ 'osType').Ninja | Should -Be 'Other'
    }
    It 'compares a name with case, and reports an extra record of a workstation type' {
        Open-Estate @{ devices = @((Get-DeviceSpec 1)); configurations = @((Get-ConfigSpec 101 'srv-01' -Uid 'uid-1'), (Get-ConfigSpec 102 'Stray PC' -Type 2)) }
        $rows = @(Invoke-Compare)
        $rows[0].Kind | Should -Be 'Mismatch'
        @($rows[0].Fields.Field) | Should -Be @('name')
        $rows[1].Kind | Should -Be 'Extra'
    }
    It 'reports a company difference and never fixes it' {
        Open-Estate @{ devices = @((Get-DeviceSpec 1)); configurations = @((Get-ConfigSpec 101 'SRV-01' -Company 6 -Uid 'uid-1')) }
        $r = @(Invoke-Compare -Extra @{ Fix = $true })[0]
        $r.Kind | Should -Be 'Mismatch'
        @($r.Fields.Field) | Should -Be @('company')
        $r.FixAction | Should -Be 'NotFixable'
        @((Get-Estate).writes) | Should -HaveCount 0
    }
    It 'lists missing and forbidden software per device when asked, and not otherwise' {
        Open-Estate @{ devices = @((Get-DeviceSpec 1), (Get-DeviceSpec 2 -Class WINDOWS_WORKSTATION)); configurations = @((Get-ConfigSpec 101 'SRV-01' -Uid 'uid-1'), (Get-ConfigSpec 102 'SRV-02' -Uid 'uid-2' -OsType 'Windows Workstation' -Type 2))
            software = @{ '1' = @(@{ name = 'Contoso Backup Agent' }, @{ name = 'Torrent Client' }); '2' = @(@{ name = 'contoso endpoint shield' }) } }
        $plain = @(Invoke-Compare)
        $plain[0].SoftwareMissing | Should -HaveCount 0
        $rows = @(Invoke-Compare -Extra @{ IncludeSoftware = $true })
        @($rows[0].SoftwareMissing) | Should -HaveCount 0
        @($rows[0].SoftwareForbidden) | Should -Be @('Torrent Client')
        @($rows[1].SoftwareMissing) | Should -Be @('Contoso Backup Agent')                              # the workstation baseline needs two products and has one (matched without regard to case)
        @($rows[1].SoftwareForbidden) | Should -HaveCount 0
    }
    It 'summarises per client' {
        Open-Estate @{ devices = @((Get-DeviceSpec 1), (Get-DeviceSpec 2), (Get-DeviceSpec 3 -Org 2)); configurations = @((Get-ConfigSpec 101 'SRV-01' -Uid 'uid-1'), (Get-ConfigSpec 105 'Retired' -Uid 'uid-gone')) }
        $sum = @(Invoke-Compare -Extra @{ Summary = $true })
        $acme = $sum | Where-Object Client -EQ 'Acme Co'
        $acme.Devices | Should -Be 2
        $acme.Ok | Should -Be 1
        $acme.Missing | Should -Be 1
        ($sum | Where-Object Client -EQ 'Company 5').Extra | Should -Be 1
        ($sum | Where-Object Client -EQ 'Birch Dental').Missing | Should -Be 1
    }
    It 'reads every configuration across pages' {
        Open-Estate @{ devices = @(1..5 | ForEach-Object { Get-DeviceSpec $_ }); configurations = @(1..5 | ForEach-Object { Get-ConfigSpec (100 + $_) "SRV-0$_" -Uid "uid-$_" }) }
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ cw_page_cap = 2 }
        @((Invoke-Compare).Kind | Where-Object { $_ -eq 'Ok' }) | Should -HaveCount 5
        @((Get-Estate).cw_requests | Where-Object { $_.path -like '*configurations' }).Count | Should -BeGreaterThan 2
    }
}

Describe 'Compare-MspInventory -Fix' {
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }
    It 'creates a missing configuration and patches the fields that differ, then proves both from a read back' {
        Open-Estate @{ devices = @((Get-DeviceSpec 1), (Get-DeviceSpec 2), (Get-DeviceSpec 3 -Class WINDOWS_WORKSTATION)); configurations = @((Get-ConfigSpec 101 'SRV-01' -Uid 'uid-1'), (Get-ConfigSpec 102 'old' -Uid 'uid-2' -OsType 'Linux')) }
        $rows = @(Invoke-Compare -Extra @{ Fix = $true; RunLog = $script:LOG })
        (@($rows.FixAction) -join ',') | Should -Be 'None,Updated,Created'
        @($rows.FixVerified) | Should -Be @($null, $true, $true)
        $state = Get-Estate
        $two = $state.configurations | Where-Object { $_.id -eq 102 }
        $two.name | Should -Be 'SRV-02'
        $two.osType | Should -Be 'Windows Server'
        $new = $state.configurations | Where-Object { $_.deviceIdentifier -eq 'uid-3' }
        $new.type.id | Should -Be 2
        $new.company.id | Should -Be 5
        $new.osType | Should -Be 'Windows Workstation'
        @($state.writes | ForEach-Object { '{0} {1}' -f $_.method, $_.route }) | Should -Be @('PATCH /company/configurations/102', "POST /company/configurations")
        $log = @(Get-Content -LiteralPath $script:LOG | ForEach-Object { $_ | ConvertFrom-Json })
        @($log | ForEach-Object { $_.kind + ':' + $_.action + ':' + $_.result }) | Should -Be @('inventory:inventory-fix:success', 'inventory:inventory-fix:success')
        @(Invoke-Compare | Where-Object Kind -NE 'Ok') | Should -HaveCount 0                            # the second comparison finds nothing to do
    }
    It 'under -WhatIf writes nothing and says what it would do' {
        Open-Estate @{ devices = @((Get-DeviceSpec 1), (Get-DeviceSpec 2)); configurations = @((Get-ConfigSpec 101 'wrong' -Uid 'uid-1')) }
        $rows = @(Invoke-Compare -Extra @{ Fix = $true; WhatIf = $true })
        @($rows.FixAction) | Should -Be @('WhatIf', 'WhatIf')
        @((Get-Estate).writes) | Should -HaveCount 0
        (@(Invoke-Compare -Extra @{ Fix = $true }).FixAction) -join ',' | Should -Be 'Updated,Created'    # the same call without -WhatIf writes
    }
    It 'never changes an extra configuration, a duplicate or an unmapped device, and never deletes' {
        Open-Estate @{ devices = @((Get-DeviceSpec 1), (Get-DeviceSpec 4 -Org 7)); configurations = @((Get-ConfigSpec 101 'SRV-01' -Uid 'uid-1'), (Get-ConfigSpec 102 'dup' -Uid 'uid-1'), (Get-ConfigSpec 103 'gone' -Uid 'uid-x')) }
        $rows = @(Invoke-Compare -Extra @{ Fix = $true })
        @($rows | Where-Object Kind -In 'Duplicate', 'Extra', 'Unmapped' | ForEach-Object FixAction | Select-Object -Unique) | Should -Be @('None')
        @((Get-Estate).writes) | Should -HaveCount 0
    }
    It 'does not call a created configuration fixed when the stored record has lost the device identifier' {
        Open-Estate @{ devices = @((Get-DeviceSpec 1)); configurations = @() }
        @(Invoke-Compare -Extra @{ Fix = $true })[0].FixVerified | Should -BeTrue                       # positive control
        Open-Estate @{ devices = @((Get-DeviceSpec 1)); configurations = @() }
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ cw_forget_identifier = $true }
        $r = @(Invoke-Compare -Extra @{ Fix = $true })[0]
        $r.FixAction | Should -Be 'Created'
        $r.FixVerified | Should -BeFalse
    }
    It 'trusts the read back, not the answer: a patch that is answered 200 and does not take is not reported as fixed' {
        Open-Estate @{ devices = @((Get-DeviceSpec 1)); configurations = @((Get-ConfigSpec 101 'wrong' -Uid 'uid-1')); lossyConfigPatches = @(101) }
        $r = @(Invoke-Compare -Extra @{ Fix = $true; RunLog = $script:LOG })[0]
        $r.FixAction | Should -Be 'Updated'
        $r.FixVerified | Should -BeFalse
        $last = Get-Content -LiteralPath $script:LOG | Select-Object -Last 1 | ConvertFrom-Json
        $last.result | Should -Be 'failure'
        $last.reason | Should -Be 'not-verified'
    }
    It 'reports a fix the stand-in refuses as Failed with the status only' {
        Open-Estate @{ devices = @(@{ id = 1; name = 'N' * 100; org = 1; nodeClass = 'WINDOWS_SERVER'; uid = 'uid-1' }); configurations = @() }
        (@(Invoke-Compare -Extra @{ Fix = $true })[0]).FixAction | Should -Be 'Created'                  # positive control
        Open-Estate @{ devices = @(@{ id = 1; name = $null; org = 1; nodeClass = 'WINDOWS_SERVER'; uid = 'uid-1' }); configurations = @() }
        $r = @(Invoke-Compare -Extra @{ Fix = $true })[0]
        $r.FixAction | Should -Be 'Failed'
        @((Get-Estate).writes) | Should -HaveCount 0
    }
}

Describe 'The ConnectWise configuration calls on their own' {
    It 'reads one configuration by id, and nothing for one that is not there' {
        Open-Estate @{ configurations = @((Get-ConfigSpec 101 'SRV-01' -Uid 'uid-1')) }
        (Get-ConnectWiseConfiguration -Session $script:cw -Id 101).name | Should -Be 'SRV-01'
        Get-ConnectWiseConfiguration -Session $script:cw -Id 999 | Should -BeNullOrEmpty
    }
    It 'refuses a configuration id given twice, so a cursor that loops ends' {
        InModuleScope MspAutomation {
            Mock Invoke-ConnectWiseRequest { [pscustomobject]@{ StatusCode = 200; Headers = @{}; Content = '[{"id":1},{"id":1}]' } }
            { Get-ConnectWiseConfiguration -Session ([pscustomobject]@{}) } | Should -Throw '*twice*'
            Mock Invoke-ConnectWiseRequest { [pscustomobject]@{ StatusCode = 200; Headers = @{}; Content = '[{"id":1},{"id":2}]' } }
            @(Get-ConnectWiseConfiguration -Session ([pscustomobject]@{})).Count | Should -Be 2
        }
    }
    It 'refuses a blank name and an empty patch before sending anything' {
        Open-Estate @{ configurations = @((Get-ConfigSpec 101 'SRV-01' -Uid 'uid-1')) }
        { New-ConnectWiseConfiguration -Session $script:cw -Name 'SRV-09' -CompanyId 5 -TypeId 1 -Confirm:$false } | Should -Not -Throw
        { New-ConnectWiseConfiguration -Session $script:cw -Name '   ' -CompanyId 5 -TypeId 1 -Confirm:$false } | Should -Throw '*blank*'
        { Update-ConnectWiseConfiguration -Session $script:cw -Id 101 -Confirm:$false } | Should -Throw '*nothing to patch*'
        (Update-ConnectWiseConfiguration -Session $script:cw -Id 101 -OsType 'Linux' -Confirm:$false).osType | Should -Be 'Linux'
        @((Get-Estate).writes) | Should -HaveCount 2
    }
    It 'compares a boolean only with a boolean' {
        InModuleScope MspAutomation {
            Test-MspSameFieldValue -Desired $false -Actual $false | Should -BeTrue
            Test-MspSameFieldValue -Desired $false -Actual 'False' | Should -BeFalse
            Test-MspSameFieldValue -Desired 'SRV' -Actual 'SRV' | Should -BeTrue
        }
    }
}

Describe 'Undo-MspInventoryFix' {
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }
    It 'puts the old values back on a configuration it updated and deactivates one it created' {
        Open-Estate @{ devices = @((Get-DeviceSpec 1), (Get-DeviceSpec 2)); configurations = @((Get-ConfigSpec 101 'old name' -Uid 'uid-1' -OsType 'Linux')) }
        $fixed = @(Invoke-Compare -Extra @{ Fix = $true })
        $undone = @($fixed | Undo-MspInventoryFix -ConnectWiseSession $script:cw -RunLog $script:LOG)
        (@($undone.Action) -join ',') | Should -Be 'Restored,Deactivated'
        @($undone.Restored) | Should -Be @($true, $true)
        $state = Get-Estate
        ($state.configurations | Where-Object { $_.id -eq 101 }).name | Should -Be 'old name'
        ($state.configurations | Where-Object { $_.id -eq 101 }).osType | Should -Be 'Linux'
        ($state.configurations | Where-Object { $_.deviceIdentifier -eq 'uid-2' }).activeFlag | Should -BeFalse
        @($state.configurations).Count | Should -Be 2                                                      # nothing was deleted
        (Get-Content -LiteralPath $script:LOG | Select-Object -Last 1 | ConvertFrom-Json).kind | Should -Be 'rollback'
    }
    It 'does not call a restore done when the old values did not come back' {
        Open-Estate @{ devices = @((Get-DeviceSpec 1)); configurations = @((Get-ConfigSpec 101 'old name' -Uid 'uid-1')) }
        $fixed = @(Invoke-Compare -Extra @{ Fix = $true })
        $null = Invoke-MspControl -StandIn $script:s -Path '/control/config' -Body @{ cw_lossy_config_patches = @(101) }
        $undone = @($fixed | Undo-MspInventoryFix -ConnectWiseSession $script:cw)
        $undone[0].Action | Should -Be 'Restored'
        $undone[0].Restored | Should -BeFalse
    }
    It 'skips rows that were not fixed and does nothing under -WhatIf' {
        Open-Estate @{ devices = @((Get-DeviceSpec 1)); configurations = @((Get-ConfigSpec 101 'old' -Uid 'uid-1')) }
        $rows = @(Invoke-Compare)
        @($rows | Undo-MspInventoryFix -ConnectWiseSession $script:cw) | Should -HaveCount 0
        $fixed = @(Invoke-Compare -Extra @{ Fix = $true })
        @($fixed | Undo-MspInventoryFix -ConnectWiseSession $script:cw -WhatIf).Action | Should -Be @('WhatIf')
        ((Get-Estate).configurations | Where-Object { $_.id -eq 101 }).name | Should -Be 'SRV-01'
    }
}

Describe 'Seeded random estates against the Python oracle' {
    BeforeAll {
        $script:seen = [System.Collections.Generic.HashSet[string]]::new()
        function Get-EstateWorld([int]$Seed) {
            $rnd = [System.Random]::new($Seed + 7000)
            function Pick($items) { $items[$rnd.Next(0, $items.Count)] }
            $classes = 'WINDOWS_SERVER', 'WINDOWS_SERVER', 'WINDOWS_WORKSTATION', 'WINDOWS_WORKSTATION', 'LINUX_WORKSTATION', 'MAC', 'ANDROID', 'windows_server'
            $osMap = @{ WINDOWS_SERVER = 'Windows Server'; WINDOWS_WORKSTATION = 'Windows Workstation'; LINUX_WORKSTATION = 'Linux'; MAC = 'macOS' }
            $devices = foreach ($i in 1..($rnd.Next(2, 9))) {
                $name = Pick @("SRV-0$i", "SRV-0$i", "WS-0$i", ('L' * 120), '')
                @{ id = $i; uid = "uid-$Seed-$i"; org = (Pick @(1, 1, 2, 2, 3, 9)); name = $(if ($name -eq '') { $null } else { $name }); nodeClass = (Pick $classes); approvalStatus = (Pick @('APPROVED', 'APPROVED', 'DECOMMISSIONED', 'PENDING')); offline = $false }
            }
            $companyOf = @{ 1 = 5; 2 = 6 }
            $configs = [System.Collections.Generic.List[object]]::new()
            $nextId = 100
            foreach ($d in $devices) {
                if ($rnd.Next(0, 100) -ge 68) { continue }
                $class = ([string]$d.nodeClass).ToUpperInvariant()
                $name = if ($d.name) { ([string]$d.name).Substring(0, [math]::Min(100, ([string]$d.name).Length)) } else { 'x' }
                $os = if ($osMap.ContainsKey($class)) { $osMap[$class] } else { 'Other' }
                $active = ($d.approvalStatus -ne 'DECOMMISSIONED')
                $company = if ($companyOf.ContainsKey($d.org)) { $companyOf[$d.org] } else { 5 }
                $c = @{ id = ++$nextId; name = $name; company = $company; typeId = (Pick @(1, 2)); active = $active; deviceIdentifier = $d.uid; fields = @{ osType = $os } }
                switch ($rnd.Next(0, 8)) { 0 { $c.name = 'renamed' } 1 { $c.fields.osType = 'Linux' } 2 { $c.active = (-not $active) } 3 { $c.company = $(if ($company -eq 5) { 6 } else { 5 }) } 4 { $c.name = 'renamed'; $c.fields.osType = 'Linux'; $c.active = (-not $active) } }
                $configs.Add($c)
                if ($rnd.Next(0, 100) -lt 8) { $configs.Add(@{ id = ++$nextId; name = 'copy'; company = $company; typeId = 1; active = $true; deviceIdentifier = $d.uid; fields = @{ osType = 'Windows Server' } }) }
            }
            foreach ($k in 1..($rnd.Next(0, 4))) {
                $e = @{ id = ++$nextId; name = "extra-$k"; company = (Pick @(5, 6, 7)); typeId = (Pick @(1, 2, 3)); active = $true; fields = @{ osType = 'Windows Server' } }
                if ($rnd.Next(0, 2) -eq 0) { $e.deviceIdentifier = "ghost-$k" }
                $configs.Add($e)
            }
            $software = @{}
            foreach ($d in $devices) { $software["$($d.id)"] = @(1..($rnd.Next(0, 4)) | ForEach-Object { @{ name = (Pick @('Contoso Backup Agent', 'Contoso Endpoint Shield', 'Torrent Client', 'contoso backup agent', 'Other App')) } }) }
            $filter = if ($rnd.Next(0, 100) -lt 15) { , @(1) } else { $null }
            $fix = ($rnd.Next(0, 100) -lt 60)
            @{ Seed = $Seed; Devices = @($devices); Configs = @($configs); Software = $software; Include = ($rnd.Next(0, 2) -eq 0); Fix = $fix; Undo = ($fix -and $rnd.Next(0, 2) -eq 0); Filter = $filter }
        }
        function Get-RowText($Row) {
            '{0}|{1}|{2}|{3}|{4}|{5}|{6}|{7}|{8}|{9}|{10}' -f $Row.Kind, $Row.Reason, $Row.DeviceId, $(if ($Row.FixAction -eq 'Created') { '' } else { $Row.ConfigurationId }), $Row.Client, $Row.OrganizationId,
            ((@($Row.Fields) | ForEach-Object { '{0}={1}~{2}' -f $_.Field, $_.Ninja, $_.ConnectWise }) -join ';'), (@($Row.SoftwareMissing) -join ';'), (@($Row.SoftwareForbidden) -join ';'), $Row.FixAction, $Row.FixVerified
        }
        function Get-OracleRowText($Row) {
            '{0}|{1}|{2}|{3}|{4}|{5}|{6}|{7}|{8}|{9}|{10}' -f $Row.kind, $Row.reason, $Row.deviceId, $(if ($Row.fixAction -eq 'Created') { '' } else { $Row.configurationId }), $Row.client, $Row.org,
            ((@($Row.fields) | ForEach-Object { '{0}={1}~{2}' -f $_.field, $_.ninja, $_.connectwise }) -join ';'), (@($Row.softwareMissing) -join ';'), (@($Row.softwareForbidden) -join ';'), $Row.fixAction, $Row.fixVerified
        }
        function Get-ConfigText($Configs) { @($Configs | ForEach-Object { '{0}|{1}|{2}|{3}|{4}|{5}' -f $_.name, $_.company.id, $(if ($_.PSObject.Properties['deviceIdentifier']) { $_.deviceIdentifier } else { '' }), $(if ($_.PSObject.Properties['osType']) { $_.osType } else { '' }), $_.activeFlag, $_.type.id }) }
    }
    BeforeEach { Mock -ModuleName MspAutomation Wait-MspInterval {} }

    It 'seed <seed>: every row, field, software list, fix, read back and the final configurations match the oracle, and so does the undo' -ForEach (1..50 | ForEach-Object { @{ seed = $_ } }) {
        $w = Get-EstateWorld $seed
        $oracleDevices = @($w.Devices | ForEach-Object { @{ id = $_.id; uid = $_.uid; org = $_.org; displayName = $_.name; nodeClass = $_.nodeClass; approvalStatus = $_.approvalStatus } })
        $oracleConfigs = @($w.Configs | ForEach-Object { $c = @{ id = $_.id; name = $_.name; company = $_.company; typeId = $_.typeId; active = $_.active; osType = $_.fields.osType }; if ($_.ContainsKey('deviceIdentifier')) { $c.deviceIdentifier = $_.deviceIdentifier }; $c })
        $oracleSoftware = @{}
        foreach ($k in $w.Software.Keys) { $oracleSoftware[$k] = @($w.Software[$k] | ForEach-Object { $_.name }) }
        $want = Invoke-MspOracle -Kind inventory -World @{ devices = $oracleDevices; configs = $oracleConfigs; software = $oracleSoftware; includeSoftware = $w.Include; fix = $w.Fix; undo = $w.Undo; orgFilter = $w.Filter }

        Open-Estate @{ devices = $w.Devices; configurations = $w.Configs; software = $w.Software }
        $p = @{}
        if ($w.Include) { $p.IncludeSoftware = $true }
        if ($w.Fix) { $p.Fix = $true }
        if ($w.Filter) { $p.OrganizationId = $w.Filter }
        $got = @(Invoke-Compare -Extra $p)

        $got.Count | Should -Be @($want.rows).Count -Because "seed $seed"
        for ($i = 0; $i -lt $got.Count; $i++) {
            (Get-RowText $got[$i]) | Should -BeExactly (Get-OracleRowText $want.rows[$i]) -Because "row $i of seed $seed"
            $null = $script:seen.Add("kind:$($got[$i].Kind)")
            if ($got[$i].FixAction -ne 'None') { $null = $script:seen.Add("fix:$($got[$i].FixAction)") }
        }
        if ($w.Undo) {
            $undone = @($got | Undo-MspInventoryFix -ConnectWiseSession $script:cw)
            $undone.Count | Should -Be @($want.undone).Count
            for ($i = 0; $i -lt $undone.Count; $i++) {
                '{0}|{1}|{2}' -f $undone[$i].Action, $undone[$i].Restored, $(if ($undone[$i].Action -eq 'Deactivated') { '' } else { $undone[$i].ConfigurationId }) | Should -BeExactly ('{0}|{1}|{2}' -f $want.undone[$i].action, $want.undone[$i].restored, $(if ($want.undone[$i].action -eq 'Deactivated') { '' } else { $want.undone[$i].configurationId }))
            }
            if ($undone.Count -gt 0) { $null = $script:seen.Add('undo') }
        }
        $haveFinal = Get-OrdinalSorted (Get-ConfigText (Get-Estate).configurations)
        $wantFinal = Get-OrdinalSorted $want.final
        ($haveFinal -join "`n") | Should -BeExactly ($wantFinal -join "`n") -Because "final configurations, seed $seed"
    }
    It 'the 50 estates reached every kind of row, every fix result and an undo (so the comparison is not vacuous)' {
        $needed = 'kind:Ok', 'kind:Missing', 'kind:Mismatch', 'kind:Extra', 'kind:Duplicate', 'kind:Unmapped', 'fix:Created', 'fix:Updated', 'fix:NotFixable', 'fix:Failed', 'undo'
        $missing = @($needed | Where-Object { -not $script:seen.Contains($_) })
        $missing | Should -HaveCount 0 -Because "these were never produced: $($missing -join ', ')"
    }
}

Describe 'The inventory mapping file' {
    BeforeAll {
        $script:mappingFile = Join-Path $PSScriptRoot '../MspAutomation/data/inventory_mapping.json'
        function Test-MappingLoad([scriptblock]$Edit) {
            $p = Get-Content -LiteralPath $script:mappingFile -Raw | ConvertFrom-Json -Depth 20
            & $Edit $p
            $f = Join-Path ([System.IO.Path]::GetTempPath()) "msp-mapping-$([guid]::NewGuid().ToString('N')).json"
            try {
                Set-Content -LiteralPath $f -Value (ConvertTo-Json -InputObject $p -Depth 20) -Encoding utf8
                InModuleScope MspAutomation -Parameters @{ f = $f } { param($f) Get-MspDataFile -Name inventory -Path $f }
            }
            finally { Remove-Item -LiteralPath $f -Force -ErrorAction SilentlyContinue }
        }
    }
    It 'loads the module file, and refuses <why> when it loads' -ForEach @(
        @{ why = 'another match key'; edit = { param($p) $p.matchKey.ninja = 'id' }; message = '*matchKey*' }
        @{ why = 'a ConnectWise field the module cannot write'; edit = { param($p) $p.fields[0].cw = 'company' }; message = '*cannot write*' }
        @{ why = 'a NinjaOne field the list does not carry'; edit = { param($p) $p.fields[0].ninja = 'serialNumber' }; message = '*does not take*' }
        @{ why = 'a field name twice'; edit = { param($p) $p.fields[1].name = 'name' }; message = '*twice*' }
        @{ why = 'no fields'; edit = { param($p) $p.fields = @() }; message = '*no fields*' }
        @{ why = 'no companies'; edit = { param($p) $p.companies = [pscustomobject]@{} }; message = '*no companies*' }
        @{ why = 'no managed type ids'; edit = { param($p) $p.managedConfigurationTypeIds = @() }; message = '*managedConfigurationTypeIds*' }
        @{ why = 'no default type'; edit = { param($p) $p.configurationTypes.default = 'x' }; message = '*default type id*' }
    ) {
        { Test-MappingLoad { param($p) $null = $p } } | Should -Not -Throw
        { Test-MappingLoad $edit } | Should -Throw $message
    }
}
