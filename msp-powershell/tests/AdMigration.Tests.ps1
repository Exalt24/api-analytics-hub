#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# LIFESPAN: permanent (part of the Windows lab's Active Directory migration; kept with the lab)
# The Active Directory migration engine of the Windows lab (lab/guest/AdMigration.Lib.ps1): the mapping reader, the dry run that lists every move and every conflict, the apply with its journal, the report that
# counts an account only after reading it back, and the undo that returns only what the journal names. None of it needs Windows: the directory is an in-memory stand-in with defects that can be switched on, so
# each rule is shown to fail when it is broken. The same engine runs for real against Active Directory in the lab (lab/tests/Migration.Vm.Tests.ps1, local only).
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', '')]
param()

BeforeAll {
    $script:lab = Join-Path $PSScriptRoot '../lab'
    . (Join-Path $script:lab 'guest/AdMigration.Lib.ps1')
    $script:mapPath = Join-Path $script:lab 'data/lab_migration.yaml'
    $script:seedPath = Join-Path $script:lab 'data/lab_migration_seed.json'
    $script:map = Read-LabMigrationMap -Path $script:mapPath
    $script:seed = Read-LabMigrationSeed -Path $script:seedPath

    # An in-memory directory. A user keeps its manager as a reference to another user, the way Active Directory keeps a distinguished name, so a rename or a move of the manager does not break the link.
    # $Defect switches a planted defect on: MoveIsSilentNoop, AddMemberIsSilentNoop, RemoveMemberIsSilentNoop, SetManagerIsSilentNoop, RenameLosesManager, MoveThrowsFor (a source account name).
    function Build-FakeDirectory {
        param([hashtable]$Defect = @{})
        $state = @{ Users = (New-Object System.Collections.Generic.List[object]); Groups = @{}; Ous = @{}; Writes = (New-Object System.Collections.Generic.List[string]); Defect = $Defect; Next = 1 }
        $toState = {
            param($u)
            $manager = ''
            if ($null -ne $u.ManagerId) { $m = @($state.Users | Where-Object { $_.Id -eq $u.ManagerId }); if ($m.Count -gt 0) { $manager = $m[0].Sam } }
            [pscustomobject]@{ Sam = $u.Sam; Upn = $u.Upn; Name = $u.Name; Ou = $u.Ou; Enabled = $u.Enabled; Title = $u.Title; Department = $u.Department; Description = $u.Description; ManagerSam = $manager; Groups = @($u.Groups.ToArray()) }
        }.GetNewClosure()
        $find = { param($sam) $hit = @($state.Users | Where-Object { $_.Sam -eq $sam }); if ($hit.Count -gt 0) { $hit[0] } else { $null } }.GetNewClosure()
        $dir = @{
            GetUser     = { param($Sam) $u = & $find $Sam; if ($u) { & $toState $u } else { $null } }.GetNewClosure()
            FindUpn     = { param($Upn) $hit = @($state.Users | Where-Object { $_.Upn -eq $Upn }); if ($hit.Count -gt 0) { & $toState $hit[0] } else { $null } }.GetNewClosure()
            FindName    = { param($Ou, $Name) $hit = @($state.Users | Where-Object { $_.Ou -eq $Ou -and $_.Name -eq $Name }); if ($hit.Count -gt 0) { & $toState $hit[0] } else { $null } }.GetNewClosure()
            OuExists    = { param($Ou) $state.Ous.ContainsKey($Ou) }.GetNewClosure()
            GroupExists = { param($Group) $state.Groups.ContainsKey($Group) }.GetNewClosure()
            MoveUser    = {
                param($Sam, $Ou)
                $state.Writes.Add("move $Sam to $Ou")
                if ($state.Defect.MoveThrowsFor -eq $Sam) { throw "Move-ADObject: access is denied for $Sam" }
                if ($state.Defect.MoveIsSilentNoop) { return }
                $u = & $find $Sam
                if (@($state.Users | Where-Object { $_.Ou -eq $Ou -and $_.Name -eq $u.Name }).Count -gt 0) { throw "Move-ADObject: an object named '$($u.Name)' already exists in $Ou" }
                $u.Ou = $Ou
            }.GetNewClosure()
            SetIdentity = {
                param($Sam, $NewSam, $NewUpn)
                $state.Writes.Add("rename $Sam to $NewSam")
                $u = & $find $Sam
                if ($NewSam -ne $Sam -and (& $find $NewSam)) { throw "Set-ADUser: the account name $NewSam is already in use" }
                $u.Sam = $NewSam
                if ($NewUpn) { $u.Upn = $NewUpn }
                if ($state.Defect.RenameLosesManager) { $u.ManagerId = $null }
            }.GetNewClosure()
            SetManager  = {
                param($Sam, $ManagerSam)
                $state.Writes.Add("manager of $Sam is $ManagerSam")
                if ($state.Defect.SetManagerIsSilentNoop) { return }
                $u = & $find $Sam
                if ($ManagerSam) { $u.ManagerId = (& $find $ManagerSam).Id } else { $u.ManagerId = $null }
            }.GetNewClosure()
            AddMember   = {
                param($Group, $Sam)
                $state.Writes.Add("add $Sam to $Group")
                if (-not $state.Groups.ContainsKey($Group)) { throw "Add-ADGroupMember: no group $Group" }
                if ($state.Defect.AddMemberIsSilentNoop) { return }
                $u = & $find $Sam
                if (-not $u.Groups.Contains($Group)) { $u.Groups.Add($Group) }
            }.GetNewClosure()
            RemoveMember = {
                param($Group, $Sam)
                $state.Writes.Add("remove $Sam from $Group")
                if ($state.Defect.RemoveMemberIsSilentNoop) { return }
                $null = (& $find $Sam).Groups.Remove($Group)
            }.GetNewClosure()
        }
        [pscustomobject]@{ Directory = $dir; State = $state; Find = $find }
    }
    function Add-FakeUser {
        param($Fake, [string]$Sam, [string]$Name, [string]$Ou, [string]$Upn = '', [bool]$Enabled = $true, [string]$Title = '', [string]$Department = '', [string]$Description = '', [string[]]$Group = @(), [string]$ManagerSam = '')
        $s = $Fake.State
        $manager = $null
        if ($ManagerSam) { $manager = (& $Fake.Find $ManagerSam).Id }
        if (-not $Upn) { $Upn = "$Sam@lab.test" }
        $s.Users.Add([pscustomobject]@{ Id = $s.Next; Sam = $Sam; Upn = $Upn; Name = $Name; Ou = $Ou; Enabled = $Enabled; Title = $Title; Department = $Department; Description = $Description; ManagerId = $manager; Groups = (New-Object System.Collections.Generic.List[string](, [string[]]$Group)) })
        $s.Next++
    }
    function Build-SeededDirectory {
        param([hashtable]$Defect = @{})
        $fake = Build-FakeDirectory -Defect $Defect
        foreach ($ou in $script:seed.Ous) { $fake.State.Ous[$ou] = $true }
        foreach ($g in $script:seed.Groups) { $fake.State.Groups[[string]$g.name] = $true }
        foreach ($u in $script:seed.Users) { Add-FakeUser -Fake $fake -Sam $u.Sam -Name $u.Name -Ou $u.Ou -Upn $u.Upn -Enabled $u.Enabled -Title $u.Title -Department $u.Department -Description $script:seed.Tag -Group $u.Groups }
        foreach ($u in @($script:seed.Users | Where-Object { $_.ManagerSam })) { (& $fake.Find $u.Sam).ManagerId = (& $fake.Find $u.ManagerSam).Id }
        return $fake
    }
    function Get-Snapshot($Fake) {
        @($Fake.State.Users | Sort-Object Id | ForEach-Object {
                $managerId = $_.ManagerId
                $mgr = @($Fake.State.Users | Where-Object { $_.Id -eq $managerId })
                '{0}|{1}|{2}|{3}|{4}|{5}|{6}|{7}|{8}' -f $_.Sam, $_.Upn, $_.Ou, $_.Enabled, $_.Title, $_.Department, $_.Description, $(if ($mgr.Count -gt 0) { $mgr[0].Sam } else { '' }), ((@($_.Groups) | Sort-Object) -join ';')
            })
    }
    function Get-MapCopy([scriptblock]$Change) {
        $copy = $script:map | ConvertTo-Json -Depth 6 | ConvertFrom-Json
        $copy.Users = @($copy.Users)
        $copy.Groups = @($copy.Groups)
        & $Change $copy
        return $copy
    }
    function Get-Row($Plan, [string]$Source) { @($Plan.Rows | Where-Object Source -EQ $Source)[0] }
    function Get-JournalPath { Join-Path ([System.IO.Path]::GetTempPath()) ('journal-{0}.json' -f [guid]::NewGuid().ToString('N')) }
    function Invoke-Migration($Fake, [string]$Journal, $Map = $script:map) {
        $plan = Get-LabMigrationPlan -Map $Map -Directory $Fake.Directory
        $journalObject = Invoke-LabMigrationApply -Plan $plan -Map $Map -Directory $Fake.Directory -JournalPath $Journal
        $comparison = @(Compare-LabMigrationState -Journal $journalObject -Directory $Fake.Directory)
        [pscustomobject]@{ Plan = $plan; Journal = $journalObject; Comparison = $comparison; Report = (Get-LabMigrationReport -Comparison $comparison -PlanRow $plan.Rows) }
    }
    function Resolve-PlantedConflict($Fake) {
        $Fake.State.Groups['NEW-Finance'] = $true
        $null = $Fake.State.Users.RemoveAll([Predicate[object]] { param($u) $u.Sam -in 'vmanalo', 'rey.q' })
    }
}

Describe 'ConvertFrom-LabMigrationYaml' {
    It 'reads the mapping the lab ships with: ten users, five group pairs, the two OUs and the default of removing source groups' {
        $m = ConvertFrom-LabMigrationYaml -Text ([System.IO.File]::ReadAllText($script:mapPath))
        @($m.Users).Count | Should -Be 10
        @($m.Groups).Count | Should -Be 5
        $m.SourceOu | Should -Be 'LegacyCorp/Staff'
        $m.TargetOu | Should -Be 'NewCorp/Staff'
        $m.RemoveSourceGroups | Should -BeTrue
        (@($m.Users) | Where-Object Source -EQ 'old.rquiambao').TargetUpn | Should -Be 'rquiambao@lab.test'
    }
    It 'reads quoted values, trailing comments and removeSourceGroups false' {
        $m = ConvertFrom-LabMigrationYaml -Text "sourceOu: 'A/B'  # the old one`ntargetOu: `"C/D`"`nremoveSourceGroups: false`ngroups:`n  `"G-1`": H-1 # pair`nusers:`n  - source: a.one`n    target: one"
        $m.SourceOu | Should -Be 'A/B'
        $m.TargetOu | Should -Be 'C/D'
        $m.RemoveSourceGroups | Should -BeFalse
        $m.Groups[0].Source | Should -Be 'G-1'
        $m.Groups[0].Target | Should -Be 'H-1'
        $m.Users[0].Target | Should -Be 'one'
    }
    It 'refuses <what>' -ForEach @(
        @{ what = 'a tab'; text = "sourceOu: A`n`tx: y"; expect = '*tabs are not allowed*' }
        @{ what = 'an anchor'; text = 'sourceOu: &a A/B'; expect = '*anchors and aliases*' }
        @{ what = 'a flow collection'; text = 'sourceOu: [A, B]'; expect = '*flow collections*' }
        @{ what = 'a block scalar'; text = 'sourceOu: |'; expect = '*block scalars*' }
        @{ what = 'a key twice'; text = "sourceOu: A/B`nsourceOu: C/D"; expect = '*appears twice*' }
        @{ what = 'a key the mapping does not use'; text = 'colour: red'; expect = '*not part of the mapping*' }
        @{ what = 'a user key the mapping does not use'; text = "users:`n  - source: a.one`n    shoeSize: 9"; expect = '*has no key ''shoeSize''*' }
        @{ what = 'a user key twice'; text = "users:`n  - source: a.one`n    target: x`n    target: y"; expect = '*appears twice in one user*' }
        @{ what = 'an indented line before any block'; text = "sourceOu: A/B`n  stray: x"; expect = '*outside the groups and users blocks*' }
        @{ what = 'a value on the users line'; text = 'users: a'; expect = '*takes an indented block*' }
        @{ what = 'a user line with no list dash first'; text = "users:`n    target: x"; expect = '*starts with ''- source:''*' }
        @{ what = 'removeSourceGroups that is not true or false'; text = 'removeSourceGroups: maybe'; expect = '*must be true or false*' }
        @{ what = 'a source group twice'; text = "groups:`n  A: B`n  A: C"; expect = '*appears twice*' }
        @{ what = 'a group line without a colon'; text = "groups:`n  just words"; expect = '*expected ''source group: target group''*' }
    ) {
        { ConvertFrom-LabMigrationYaml -Text $text } | Should -Throw $expect
    }
}

Describe 'Read-LabMigrationMap' {
    It 'reads the shipped YAML, with a hash of the file that does not change with its line endings' {
        $script:map.Users.Count | Should -Be 10
        $script:map.Sha256 | Should -Match '^[0-9a-f]{64}$'
        $crlf = Join-Path ([System.IO.Path]::GetTempPath()) ('map-{0}.yaml' -f [guid]::NewGuid().ToString('N'))
        try {
            [System.IO.File]::WriteAllText($crlf, ([System.IO.File]::ReadAllText($script:mapPath).Replace("`r`n", "`n").Replace("`n", "`r`n")))
            (Read-LabMigrationMap -Path $crlf).Sha256 | Should -Be $script:map.Sha256
        }
        finally { Remove-Item -LiteralPath $crlf -Force -ErrorAction SilentlyContinue }
    }
    It 'reads a users CSV and a group CSV, and keeps the source groups when asked' {
        $dir = Join-Path ([System.IO.Path]::GetTempPath()) ('mapcsv-{0}' -f [guid]::NewGuid().ToString('N'))
        $null = New-Item -ItemType Directory -Path $dir
        try {
            Set-Content -LiteralPath (Join-Path $dir 'u.csv') -Value "Source,Target,TargetOu,TargetUpn`nold.a,newa,,`nold.b,newb,Other/Ou,newb@x.test" -Encoding utf8
            Set-Content -LiteralPath (Join-Path $dir 'g.csv') -Value "SourceGroup,TargetGroup`nLEG,NEW" -Encoding utf8
            $m = Read-LabMigrationMap -Path (Join-Path $dir 'u.csv') -GroupMapPath (Join-Path $dir 'g.csv') -SourceOu 'Old/Staff' -TargetOu 'New/Staff' -KeepSourceGroups
            $m.Users.Count | Should -Be 2
            $m.Users[1].TargetOu | Should -Be 'Other/Ou'
            $m.Groups[0].Target | Should -Be 'NEW'
            $m.RemoveSourceGroups | Should -BeFalse
            { Read-LabMigrationMap -Path (Join-Path $dir 'u.csv') -SourceOu 'Old/Staff' } | Should -Throw '*has no target OU*'
        }
        finally { Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue }
    }
    It 'refuses <what>' -ForEach @(
        @{ what = 'a user with an invalid account name'; yaml = "sourceOu: A/B`ntargetOu: C/D`nusers:`n  - source: Bad Name`n    target: ok"; expect = '*not a valid account name for source*' }
        @{ what = 'a source named twice'; yaml = "sourceOu: A/B`ntargetOu: C/D`nusers:`n  - source: aa`n    target: x1`n  - source: aa`n    target: x2"; expect = '*the source ''aa'' appears twice*' }
        @{ what = 'a target named twice'; yaml = "sourceOu: A/B`ntargetOu: C/D`nusers:`n  - source: aa`n    target: xx`n  - source: bb`n    target: xx"; expect = '*the target ''xx'' appears twice*' }
        @{ what = 'a user with no target OU and no default'; yaml = "sourceOu: A/B`nusers:`n  - source: aa`n    target: xx"; expect = '*has no target OU*' }
        @{ what = 'a source OU that is not a path'; yaml = "sourceOu: A//B`ntargetOu: C/D`nusers:`n  - source: aa`n    target: xx"; expect = '*not an OU path*' }
        @{ what = 'a principal name that is not name@domain'; yaml = "sourceOu: A/B`ntargetOu: C/D`nusers:`n  - source: aa`n    target: xx`n    targetUpn: nobody"; expect = '*is not name@domain*' }
        @{ what = 'a mapping with no users'; yaml = "sourceOu: A/B`ntargetOu: C/D"; expect = '*lists no users*' }
    ) {
        $file = Join-Path ([System.IO.Path]::GetTempPath()) ('map-{0}.yaml' -f [guid]::NewGuid().ToString('N'))
        try { Set-Content -LiteralPath $file -Value $yaml -Encoding utf8; { Read-LabMigrationMap -Path $file } | Should -Throw $expect }
        finally { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
    }
    It 'refuses a file that is not YAML or CSV, and a file that does not exist' {
        $file = Join-Path ([System.IO.Path]::GetTempPath()) ('map-{0}.txt' -f [guid]::NewGuid().ToString('N'))
        try { Set-Content -LiteralPath $file -Value 'x'; { Read-LabMigrationMap -Path $file } | Should -Throw '*must be a .yaml, .yml or .csv*' }
        finally { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
        { Read-LabMigrationMap -Path (Join-Path ([System.IO.Path]::GetTempPath()) 'no-such-map.yaml') } | Should -Throw '*does not exist*'
    }
    It 'refuses a group mapped twice when the mapping object is checked directly' {
        $bad = [pscustomobject]@{ SourceOu = 'A/B'; TargetOu = 'C/D'; Users = @([pscustomobject]@{ Source = 'aa'; Target = 'bb'; TargetOu = ''; TargetUpn = '' }); Groups = @([pscustomobject]@{ Source = 'G'; Target = 'H' }, [pscustomobject]@{ Source = 'G'; Target = 'I' }) }
        { Assert-LabMigrationMap -Map $bad } | Should -Throw '*mapped twice*'
    }
}

Describe 'Read-LabMigrationSeed' {
    It 'reads the shipped seed: six OUs, ten groups, twelve accounts of which two are planted, and one target group left out on purpose' {
        $script:seed.Ous.Count | Should -Be 6
        $script:seed.Groups.Count | Should -Be 10
        $script:seed.Users.Count | Should -Be 12
        @($script:seed.Users | Where-Object Role -Like 'planted*').Count | Should -Be 2
        @($script:seed.Groups | Where-Object name -EQ 'NEW-Finance').Count | Should -Be 0
    }
    It 'refuses <what>' -ForEach @(
        @{ what = 'a user in an OU that is not listed'; change = { param($s) $s.users[0].ou = 'Nowhere/Staff' }; expect = '*not in the OU list*' }
        @{ what = 'a group that is not declared'; change = { param($s) $s.users[0].groups = @('GHOST') }; expect = '*not declared*' }
        @{ what = 'a manager that is not declared'; change = { param($s) $s.users[1].managerSam = 'old.nobody' }; expect = '*who is not declared*' }
        @{ what = 'an account listed twice'; change = { param($s) $s.users[1].sam = 'old.mramos' }; expect = '*listed twice*' }
        @{ what = 'an OU listed before its parent'; change = { param($s) $s.ous = @($s.ous[1], $s.ous[0]) + @($s.ous[2..5]) }; expect = '*before its parent*' }
        @{ what = 'two accounts of one OU with one display name'; change = { param($s) $s.users[1].givenName = 'Maria'; $s.users[1].surname = 'Ramos' }; expect = '*share the display name*' }
        @{ what = 'a group scope that does not exist'; change = { param($s) $s.groups[0].scope = 'Planetary' }; expect = '*has the scope*' }
        @{ what = 'a version other than 1'; change = { param($s) $s.version = 2 }; expect = '*version must be 1*' }
    ) {
        $copy = Get-Content -LiteralPath $script:seedPath -Raw | ConvertFrom-Json
        & $change $copy
        $file = Join-Path ([System.IO.Path]::GetTempPath()) ('seed-{0}.json' -f [guid]::NewGuid().ToString('N'))
        try { Set-Content -LiteralPath $file -Value ($copy | ConvertTo-Json -Depth 8) -Encoding utf8; { Read-LabMigrationSeed -Path $file } | Should -Throw $expect }
        finally { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
    }
}

Describe 'what an account reads as after the migration' {
    It 'gives the mapping''s own principal name, else the new account name with the suffix it had, else the old name' {
        Get-LabMigrationTargetUpn -User ([pscustomobject]@{ Source = 'old.a'; Target = 'a'; TargetUpn = 'x@y.test' }) -CurrentUpn 'old.a@lab.test' | Should -Be 'x@y.test'
        Get-LabMigrationTargetUpn -User ([pscustomobject]@{ Source = 'old.a'; Target = 'a'; TargetUpn = '' }) -CurrentUpn 'old.a@lab.test' | Should -Be 'a@lab.test'
        Get-LabMigrationTargetUpn -User ([pscustomobject]@{ Source = 'same'; Target = 'same'; TargetUpn = '' }) -CurrentUpn 'same@lab.test' | Should -Be 'same@lab.test'
    }
    It 'swaps each mapped group for its target, drops the source when the mapping removes it, and leaves a group it does not know' {
        @(Get-LabMigrationTargetGroup -Map $script:map -Groups @('LEG-Sales', 'LEG-Staff', 'LEG-Extra')) | Should -Be @('LEG-Extra', 'NEW-Sales', 'NEW-Staff')
        $keep = Get-MapCopy { param($m) $m.RemoveSourceGroups = $false }
        @(Get-LabMigrationTargetGroup -Map $keep -Groups @('LEG-Ops')) | Should -Be @('LEG-Ops', 'NEW-Ops')
    }
    It 'gives a user''s own target OU before the mapping''s default' {
        Get-LabMigrationTargetOu -Map $script:map -User ([pscustomobject]@{ TargetOu = 'Other/Ou' }) | Should -Be 'Other/Ou'
        Get-LabMigrationTargetOu -Map $script:map -User ([pscustomobject]@{ TargetOu = '' }) | Should -Be 'NewCorp/Staff'
    }
}

Describe 'Get-LabMigrationPlan, the dry run' {
    It 'lists seven moves and three conflicts for the shipped scenario, and writes nothing to the directory' {
        $fake = Build-SeededDirectory
        $before = Get-Snapshot $fake
        $plan = Get-LabMigrationPlan -Map $script:map -Directory $fake.Directory
        $plan.Ready | Should -Be 7
        $plan.Conflict | Should -Be 3
        $plan.AlreadyMigrated | Should -Be 0
        @($plan.Rows).Count | Should -Be 10
        $fake.State.Writes.Count | Should -Be 0
        (Get-Snapshot $fake) | Should -Be $before
    }
    It 'names the three seeded conflicts by kind and by the account or group involved' {
        $plan = Get-LabMigrationPlan -Map $script:map -Directory (Build-SeededDirectory).Directory
        ((Get-Row $plan 'old.vmanalo').Conflicts -join ' | ') | Should -BeLike '*SamClash: the account name vmanalo belongs to another account in NewCorp/Staff*'
        ((Get-Row $plan 'old.nespino').Conflicts -join ' | ') | Should -BeLike '*TargetGroupMissing: the group NEW-Finance (for LEG-Finance) does not exist*'
        ((Get-Row $plan 'old.rquiambao').Conflicts -join ' | ') | Should -BeLike "*NameClash: NewCorp/Staff already holds an account named 'Rey Quiambao' (rey.q)*"
        @($plan.Rows | Where-Object Status -EQ 'Conflict').Source | Should -Be @('old.vmanalo', 'old.nespino', 'old.rquiambao')
    }
    It 'plans the swapped groups, the new principal name and the target OU of a Ready account' {
        $row = Get-Row (Get-LabMigrationPlan -Map $script:map -Directory (Build-SeededDirectory).Directory) 'old.pdizon'
        $row.Status | Should -Be 'Ready'
        $row.TargetOu | Should -Be 'NewCorp/Staff'
        $row.TargetUpn | Should -Be 'pdizon@lab.test'
        $row.GroupAdds | Should -Be @('NEW-Sales', 'NEW-Staff')
        $row.GroupRemoves | Should -Be @('LEG-Sales', 'LEG-Staff')
    }
    It 'says a group the mapping does not know stays as it is, without making it a conflict' {
        $row = Get-Row (Get-LabMigrationPlan -Map $script:map -Directory (Build-SeededDirectory).Directory) 'old.pdizon'
        $row.Notices | Should -Contain 'GroupNotMapped: LEG-Extra is not in the mapping and stays as it is'
        $row.Conflicts | Should -HaveCount 0
    }
    It 'names a conflict for <what>' -ForEach @(
        @{ what = 'a source account that does not exist'; kind = 'SourceMissing'; change = { param($f, $m) $null = $f.State.Users.RemoveAll([Predicate[object]] { param($u) $u.Sam -eq 'old.jnavarro' }) } }
        @{ what = 'a source account outside the source OU'; kind = 'NotInSourceOu'; change = { param($f, $m) (& $f.Find 'old.jnavarro').Ou = 'LegacyCorp/Groups' } }
        @{ what = 'a target OU that does not exist'; kind = 'TargetOuMissing'; change = { param($f, $m) ($m.Users | Where-Object Source -EQ 'old.jnavarro').TargetOu = 'NewCorp/Nowhere' } }
        @{ what = 'a principal name another account already has'; kind = 'UpnClash'; change = { param($f, $m) Add-FakeUser -Fake $f -Sam 'someone.else' -Name 'Some One' -Ou 'NewCorp/Groups' -Upn 'jnavarro@lab.test' } }
        @{ what = 'two rows that would produce one principal name'; kind = 'DuplicateTarget'; change = { param($f, $m) ($m.Users | Where-Object Source -EQ 'old.jnavarro').TargetUpn = 'same@lab.test'; ($m.Users | Where-Object Source -EQ 'old.kcastillo').TargetUpn = 'same@lab.test' } }
    ) {
        $fake = Build-SeededDirectory
        $m = Get-MapCopy { }
        & $change $fake $m
        $plan = Get-LabMigrationPlan -Map $m -Directory $fake.Directory
        $row = Get-Row $plan 'old.jnavarro'
        $row.Status | Should -Be 'Conflict'
        ($row.Conflicts -join ' ') | Should -BeLike "*${kind}:*"
    }
    It 'reads a source that is gone and a target that sits in the target OU as AlreadyMigrated, and a target in another OU as a conflict' {
        $fake = Build-SeededDirectory
        $null = Invoke-Migration $fake (Get-JournalPath)
        $plan = Get-LabMigrationPlan -Map $script:map -Directory $fake.Directory
        @($plan.Rows | Where-Object Status -EQ 'AlreadyMigrated').Count | Should -Be 7
        (& $fake.Find 'mramos').Ou = 'LegacyCorp/Groups'
        $again = Get-LabMigrationPlan -Map $script:map -Directory $fake.Directory
        (Get-Row $again 'old.mramos').Status | Should -Be 'Conflict'
        (Get-Row $again 'old.mramos').Conflicts[0] | Should -BeLike 'SourceMissing*'
    }
    It 'does not add an account to a target group it is already in, and still takes it out of the source group' {
        $fake = Build-SeededDirectory
        (& $fake.Find 'old.jnavarro').Groups.Add('NEW-Ops')
        $row = Get-Row (Get-LabMigrationPlan -Map $script:map -Directory $fake.Directory) 'old.jnavarro'
        $row.GroupAdds | Should -Be @('NEW-Staff')
        $row.GroupRemoves | Should -Be @('LEG-Ops', 'LEG-Staff')
    }
    It 'reads an account already in the target OU with nothing to change as AlreadyMigrated, not as a move' {
        $fake = Build-SeededDirectory
        Add-FakeUser -Fake $fake -Sam 'stay.put' -Name 'Stay Put' -Ou 'NewCorp/Staff'
        $m = Get-MapCopy { param($c) $c.Users = @($c.Users) + @([pscustomobject]@{ Source = 'stay.put'; Target = 'stay.put'; TargetOu = ''; TargetUpn = '' }) }
        (Get-Row (Get-LabMigrationPlan -Map $m -Directory $fake.Directory) 'stay.put').Status | Should -Be 'AlreadyMigrated'
    }
    It 'refuses a directory that lacks a script block' {
        { Get-LabMigrationPlan -Map $script:map -Directory @{ GetUser = { } } } | Should -Throw "*has no 'FindUpn' script block*"
    }
}

Describe 'Invoke-LabMigrationApply and the report' {
    It 'moves the seven Ready accounts, leaves the three conflicts exactly as they were, and reports seven Verified, three Conflict and the run Incomplete' {
        $fake = Build-SeededDirectory
        $untouched = @('old.vmanalo', 'old.nespino', 'old.rquiambao', 'vmanalo', 'rey.q') | ForEach-Object { $s = & $fake.Find $_; '{0}|{1}|{2}' -f $s.Sam, $s.Ou, ((@($s.Groups) | Sort-Object) -join ';') }
        $run = Invoke-Migration $fake (Get-JournalPath)
        $run.Report.Verified | Should -Be 7
        $run.Report.Conflict | Should -Be 3
        $run.Report.Mismatch | Should -Be 0
        $run.Report.Missing | Should -Be 0
        $run.Report.Outcome | Should -Be 'Incomplete'
        @($run.Journal.Entries | Where-Object State -EQ 'Applied').Count | Should -Be 7
        $after = @('old.vmanalo', 'old.nespino', 'old.rquiambao', 'vmanalo', 'rey.q') | ForEach-Object { $s = & $fake.Find $_; '{0}|{1}|{2}' -f $s.Sam, $s.Ou, ((@($s.Groups) | Sort-Object) -join ';') }
        $after | Should -Be $untouched
    }
    It 'puts each moved account in the target OU under its new name and principal name, with its attributes kept' {
        $fake = Build-SeededDirectory
        $null = Invoke-Migration $fake (Get-JournalPath)
        $u = & $fake.Find 'pdizon'
        $u.Ou | Should -Be 'NewCorp/Staff'
        $u.Upn | Should -Be 'pdizon@lab.test'
        $u.Title | Should -Be 'Sales Manager'
        $u.Department | Should -Be 'Sales'
        $u.Description | Should -Be 'lab-migration-seed'
        $u.Enabled | Should -BeTrue
        (& $fake.Find 'tabad').Enabled | Should -BeFalse
        & $fake.Find 'old.pdizon' | Should -BeNullOrEmpty
    }
    It 're-creates the memberships in the target groups, removes the source groups, and leaves a group the mapping does not know' {
        $fake = Build-SeededDirectory
        $null = Invoke-Migration $fake (Get-JournalPath)
        @((& $fake.Find 'pdizon').Groups | Sort-Object) | Should -Be @('LEG-Extra', 'NEW-Sales', 'NEW-Staff')
        @((& $fake.Find 'mramos').Groups | Sort-Object) | Should -Be @('NEW-Ops', 'NEW-Staff')
        @((& $fake.Find 'tabad').Groups | Sort-Object) | Should -Be @('NEW-Staff')
    }
    It 'keeps the manager link through the move and the rename, and reads it back as the migrated manager' {
        $fake = Build-SeededDirectory
        $run = Invoke-Migration $fake (Get-JournalPath)
        (& $fake.Find 'jnavarro').ManagerId | Should -Be (& $fake.Find 'mramos').Id
        $dir = $fake.Directory
        (& $dir.GetUser 'jnavarro').ManagerSam | Should -Be 'mramos'
        (& $dir.GetUser 'lsoriano').ManagerSam | Should -Be 'pdizon'
        @($run.Journal.Entries | Where-Object ManagerRepointed).Count | Should -Be 0
    }
    It 'keeps the source groups too when the mapping says so' {
        $fake = Build-SeededDirectory
        $keep = Get-MapCopy { param($m) $m.RemoveSourceGroups = $false }
        $run = Invoke-Migration -Fake $fake -Journal (Get-JournalPath) -Map $keep
        @((& $fake.Find 'mramos').Groups | Sort-Object) | Should -Be @('LEG-Ops', 'LEG-Staff', 'NEW-Ops', 'NEW-Staff')
        $run.Report.Verified | Should -Be 7
    }
    It 'journals what it moved: the state before, what the account should read as, and each step that happened' {
        $run = Invoke-Migration (Build-SeededDirectory) (Get-JournalPath)
        $e = $run.Journal.Entries | Where-Object Source -EQ 'old.mramos'
        $e.State | Should -Be 'Applied'
        $e.Before.Ou | Should -Be 'LegacyCorp/Staff'
        $e.Before.Sam | Should -Be 'old.mramos'
        $e.Expected.Ou | Should -Be 'NewCorp/Staff'
        $e.Expected.Sam | Should -Be 'mramos'
        $e.Moved | Should -BeTrue
        $e.Renamed | Should -BeTrue
        $e.GroupsAdded | Should -Be @('NEW-Ops', 'NEW-Staff')
        $e.GroupsRemoved | Should -Be @('LEG-Ops', 'LEG-Staff')
        $run.Journal.MapSha256 | Should -Be $script:map.Sha256
    }
    It 'saves the journal after the run so a later undo can read it, and reads it back the same' {
        $path = Get-JournalPath
        $null = Invoke-Migration (Build-SeededDirectory) $path
        (Read-LabMigrationJournal -Path $path).Entries.Count | Should -Be 7
        (Read-LabMigrationJournal -Path $path).Entries[0].Expected.Groups | Should -Be @('NEW-Ops', 'NEW-Staff')
        Remove-Item -LiteralPath $path -Force
    }
    It 'finishes the three conflicts once they are resolved, and reports ten Verified, no Conflict and the run Complete' {
        $fake = Build-SeededDirectory
        $path = Get-JournalPath
        $null = Invoke-Migration $fake $path
        Resolve-PlantedConflict $fake
        $run = Invoke-Migration $fake $path
        $run.Plan.AlreadyMigrated | Should -Be 7
        $run.Plan.Ready | Should -Be 3
        $run.Report.Verified | Should -Be 10
        $run.Report.Conflict | Should -Be 0
        $run.Report.Outcome | Should -Be 'Complete'
        @($run.Journal.Entries).Count | Should -Be 10
        @((& $fake.Find 'nespino').Groups | Sort-Object) | Should -Be @('NEW-Finance', 'NEW-Staff')
    }
    It 'does nothing the second time: no write, no new journal entry, the same report' {
        $fake = Build-SeededDirectory
        $path = Get-JournalPath
        Resolve-PlantedConflict $fake
        $null = Invoke-Migration $fake $path
        $writes = $fake.State.Writes.Count
        $run = Invoke-Migration $fake $path
        $fake.State.Writes.Count | Should -Be $writes
        @($run.Journal.Entries).Count | Should -Be 10
        $run.Report.Outcome | Should -Be 'Complete'
    }
    It 'writes the journal before it makes the next change, so a failure leaves a record to undo from' {
        $fake = Build-SeededDirectory
        $path = Get-JournalPath
        $fake.State.Defect.MoveThrowsFor = 'old.kcastillo'
        $run = Invoke-Migration $fake $path
        $failed = $run.Journal.Entries | Where-Object Source -EQ 'old.kcastillo'
        $failed.State | Should -Be 'Failed'
        $failed.Error | Should -BeLike '*access is denied*'
        @($run.Journal.Entries | Where-Object State -EQ 'Applied').Count | Should -Be 6
        (Read-LabMigrationJournal -Path $path).Entries.Count | Should -Be 7
    }
    It 'tries an account that failed again on the next run and replaces its journal entry instead of adding a second one' {
        $fake = Build-SeededDirectory
        $path = Get-JournalPath
        $fake.State.Defect.MoveThrowsFor = 'old.kcastillo'
        $null = Invoke-Migration $fake $path
        $fake.State.Defect.MoveThrowsFor = ''
        $run = Invoke-Migration $fake $path
        @($run.Journal.Entries | Where-Object Source -EQ 'old.kcastillo').Count | Should -Be 1
        (@($run.Journal.Entries | Where-Object Source -EQ 'old.kcastillo')[0]).State | Should -Be 'Applied'
        $run.Report.Verified | Should -Be 7
    }
}

Describe 'the report counts an account only after reading it back' {
    It 'does not count a move that did not happen: the journal says moved and the read-back says the old OU' {
        $fake = Build-SeededDirectory -Defect @{ MoveIsSilentNoop = $true }
        $run = Invoke-Migration $fake (Get-JournalPath)
        @($run.Journal.Entries | Where-Object Moved).Count | Should -Be 7
        $run.Report.Verified | Should -Be 0
        $run.Report.Mismatch | Should -Be 7
        ($run.Comparison | Select-Object -First 1).Differences[0] | Should -BeLike 'OU is LegacyCorp/Staff, expected NewCorp/Staff'
        $run.Report.Outcome | Should -Be 'Incomplete'
    }
    It 'does not count a membership that was not added' {
        $run = Invoke-Migration (Build-SeededDirectory -Defect @{ AddMemberIsSilentNoop = $true }) (Get-JournalPath)
        $run.Report.Verified | Should -Be 0
        (($run.Comparison | Select-Object -First 1).Differences -join ' ') | Should -BeLike '*groups are*expected*NEW-*'
    }
    It 'does not count a membership that was not removed from the source group' {
        $run = Invoke-Migration (Build-SeededDirectory -Defect @{ RemoveMemberIsSilentNoop = $true }) (Get-JournalPath)
        $run.Report.Verified | Should -Be 0
        (($run.Comparison | Select-Object -First 1).Differences -join ' ') | Should -BeLike '*LEG-*'
    }
    It 're-points the manager when the read-back differs, and counts the account only once it reads right' {
        $fake = Build-SeededDirectory -Defect @{ RenameLosesManager = $true }
        $run = Invoke-Migration $fake (Get-JournalPath)
        @($run.Journal.Entries | Where-Object ManagerRepointed).Count | Should -Be 5
        $run.Report.Verified | Should -Be 7
        (& $fake.Directory.GetUser 'jnavarro').ManagerSam | Should -Be 'mramos'
        (& $fake.Directory.GetUser 'lsoriano').ManagerSam | Should -Be 'pdizon'
    }
    It 'does not count an account whose manager could not be re-pointed' {
        $run = Invoke-Migration (Build-SeededDirectory -Defect @{ RenameLosesManager = $true; SetManagerIsSilentNoop = $true }) (Get-JournalPath)
        $run.Report.Mismatch | Should -Be 5
        $run.Report.Verified | Should -Be 2
        ($run.Comparison | Where-Object Target -EQ 'jnavarro').Differences[0] | Should -BeLike "manager is '', expected 'mramos'"
    }
    It 'reports an account that vanished after the apply as Missing' {
        $fake = Build-SeededDirectory
        $run = Invoke-Migration $fake (Get-JournalPath)
        $null = $fake.State.Users.RemoveAll([Predicate[object]] { param($u) $u.Sam -eq 'rflores' })
        $comparison = @(Compare-LabMigrationState -Journal $run.Journal -Directory $fake.Directory)
        ($comparison | Where-Object Target -EQ 'rflores').Status | Should -Be 'Missing'
        (Get-LabMigrationReport -Comparison $comparison -PlanRow $run.Plan.Rows).Missing | Should -Be 1
    }
    It 'names each kind of drift after the apply: <what>' -ForEach @(
        @{ what = 'OU'; change = { param($u) $u.Ou = 'NewCorp/Groups' }; like = 'OU is NewCorp/Groups*' }
        @{ what = 'principal name'; change = { param($u) $u.Upn = 'changed@lab.test' }; like = 'principal name is changed@lab.test*' }
        @{ what = 'enabled flag'; change = { param($u) $u.Enabled = $false }; like = 'Enabled is False*' }
        @{ what = 'title'; change = { param($u) $u.Title = 'Intern' }; like = "Title is 'Intern'*" }
        @{ what = 'department'; change = { param($u) $u.Department = 'Legal' }; like = "Department is 'Legal'*" }
        @{ what = 'description'; change = { param($u) $u.Description = 'edited' }; like = "Description is 'edited'*" }
        @{ what = 'manager'; change = { param($u) $u.ManagerId = $null }; like = "manager is '', expected 'mramos'*" }
        @{ what = 'a group'; change = { param($u) $null = $u.Groups.Remove('NEW-Ops') }; like = 'groups are*' }
    ) {
        $fake = Build-SeededDirectory
        $run = Invoke-Migration $fake (Get-JournalPath)
        & $change (& $fake.Find 'jnavarro')
        $row = @(Compare-LabMigrationState -Journal $run.Journal -Directory $fake.Directory) | Where-Object Target -EQ 'jnavarro'
        $row.Status | Should -Be 'Mismatch'
        ($row.Differences -join ' | ') | Should -BeLike "*$like"
    }
    It 'makes the run Incomplete when an account reads Mismatch and no conflict is left' {
        $fake = Build-SeededDirectory
        Resolve-PlantedConflict $fake
        $run = Invoke-Migration -Fake $fake -Journal (Get-JournalPath)
        $run.Report.Outcome | Should -Be 'Complete'
        (& $fake.Find 'mramos').Title = 'Intern'
        $report = Get-LabMigrationReport -Comparison @(Compare-LabMigrationState -Journal $run.Journal -Directory $fake.Directory) -PlanRow $run.Plan.Rows
        $report.Conflict | Should -Be 0
        $report.Mismatch | Should -Be 1
        $report.Outcome | Should -Be 'Incomplete'
    }
    It 'makes the run Incomplete when an account reads Missing and no conflict is left' {
        $fake = Build-SeededDirectory
        Resolve-PlantedConflict $fake
        $run = Invoke-Migration -Fake $fake -Journal (Get-JournalPath)
        $null = $fake.State.Users.RemoveAll([Predicate[object]] { param($u) $u.Sam -eq 'tabad' })
        $report = Get-LabMigrationReport -Comparison @(Compare-LabMigrationState -Journal $run.Journal -Directory $fake.Directory) -PlanRow $run.Plan.Rows
        $report.Conflict | Should -Be 0
        $report.Missing | Should -Be 1
        $report.Outcome | Should -Be 'Incomplete'
    }
    It 'keeps the run Incomplete while a row the plan calls AlreadyMigrated was never read back from a journal' {
        $plan = [pscustomobject]@{ Rows = @([pscustomobject]@{ Source = 'a'; Target = 'b'; Status = 'AlreadyMigrated' }) }
        $report = Get-LabMigrationReport -Comparison @() -PlanRow $plan.Rows
        $report.Unproven | Should -Be 1
        $report.Outcome | Should -Be 'Incomplete'
    }
    It 'counts an empty comparison as nothing verified and nothing wrong' {
        $r = Get-LabMigrationReport -Comparison @() -PlanRow @()
        $r.Verified | Should -Be 0
        $r.Outcome | Should -Be 'Complete'
    }
    It 'refuses a journal written by another version of the code' {
        $path = Get-JournalPath
        try { Set-Content -LiteralPath $path -Value '{"Version": 2, "Entries": []}'; { Read-LabMigrationJournal -Path $path } | Should -Throw '*reads version 1*' }
        finally { Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue }
    }
}

Describe 'Invoke-LabMigrationUndo' {
    It 'puts every account the migration moved back as it was: the whole directory reads the same as before the run' {
        $fake = Build-SeededDirectory
        $path = Get-JournalPath
        $before = Get-Snapshot $fake
        $null = Invoke-Migration $fake $path
        (Get-Snapshot $fake) | Should -Not -Be $before
        $undo = Invoke-LabMigrationUndo -Directory $fake.Directory -JournalPath $path
        $undo.Restored | Should -Be 7
        $undo.Skipped | Should -Be 0
        $undo.Unverified | Should -Be 0
        (Get-Snapshot $fake) | Should -Be $before
    }
    It 'returns only what the journal names: an account somebody else made in the target OU stays where it is' {
        $fake = Build-SeededDirectory
        $path = Get-JournalPath
        $null = Invoke-Migration $fake $path
        Add-FakeUser -Fake $fake -Sam 'hand.made' -Name 'Hand Made' -Ou 'NewCorp/Staff' -Group @('NEW-Ops')
        $undo = Invoke-LabMigrationUndo -Directory $fake.Directory -JournalPath $path
        $undo.Restored | Should -Be 7
        (& $fake.Find 'hand.made').Ou | Should -Be 'NewCorp/Staff'
        @((& $fake.Find 'hand.made').Groups) | Should -Be @('NEW-Ops')
        (& $fake.Find 'vmanalo').Ou | Should -Be 'NewCorp/Staff'
    }
    It 'leaves an account alone that somebody moved after the migration, and says so' {
        $fake = Build-SeededDirectory
        $path = Get-JournalPath
        $null = Invoke-Migration $fake $path
        (& $fake.Find 'kcastillo').Ou = 'NewCorp/Groups'
        $undo = Invoke-LabMigrationUndo -Directory $fake.Directory -JournalPath $path
        $undo.Skipped | Should -Be 1
        $undo.Restored | Should -Be 6
        (& $fake.Find 'kcastillo').Ou | Should -Be 'NewCorp/Groups'
        ($undo.Rows | Where-Object Source -EQ 'old.kcastillo').Detail | Should -BeLike '*sits in NewCorp/Groups now*'
    }
    It 'does not count a restore it could not read back' {
        $fake = Build-SeededDirectory
        $path = Get-JournalPath
        $null = Invoke-Migration $fake $path
        $fake.State.Defect.MoveIsSilentNoop = $true
        $undo = Invoke-LabMigrationUndo -Directory $fake.Directory -JournalPath $path
        $undo.Restored | Should -Be 0
        $undo.Unverified | Should -Be 7
        ($undo.Rows | Select-Object -First 1).Detail | Should -BeLike 'OU is NewCorp/Staff, expected LegacyCorp/Staff*'
    }
    It 'does not count a membership that was not put back' {
        $fake = Build-SeededDirectory
        $path = Get-JournalPath
        $null = Invoke-Migration $fake $path
        $fake.State.Defect.AddMemberIsSilentNoop = $true
        $undo = Invoke-LabMigrationUndo -Directory $fake.Directory -JournalPath $path
        $undo.Unverified | Should -Be 7
        ($undo.Rows | Select-Object -First 1).Detail | Should -BeLike 'not back in LEG-*'
    }
    It 'does not count a group the migration added that is still there' {
        $fake = Build-SeededDirectory
        $path = Get-JournalPath
        $null = Invoke-Migration $fake $path
        $fake.State.Defect.RemoveMemberIsSilentNoop = $true
        $undo = Invoke-LabMigrationUndo -Directory $fake.Directory -JournalPath $path
        $undo.Unverified | Should -Be 7
        ($undo.Rows | Select-Object -First 1).Detail | Should -BeLike '*still in NEW-*'
    }
    It 'puts a manager link back that the migration re-pointed' {
        $fake = Build-SeededDirectory -Defect @{ RenameLosesManager = $true }
        $path = Get-JournalPath
        $null = Invoke-Migration $fake $path
        $undo = Invoke-LabMigrationUndo -Directory $fake.Directory -JournalPath $path
        $undo.Restored | Should -Be 7
        (& $fake.Directory.GetUser 'old.jnavarro').ManagerSam | Should -Be 'old.mramos'
        (& $fake.Directory.GetUser 'old.lsoriano').ManagerSam | Should -Be 'old.pdizon'
    }
    It 'undoes a half-done account from the steps the journal recorded, and a second undo changes nothing' {
        $fake = Build-SeededDirectory
        $path = Get-JournalPath
        $before = Get-Snapshot $fake
        $fake.State.Defect.MoveThrowsFor = 'old.kcastillo'
        $null = Invoke-Migration $fake $path
        $fake.State.Defect.MoveThrowsFor = ''
        $undo = Invoke-LabMigrationUndo -Directory $fake.Directory -JournalPath $path
        $undo.Restored | Should -Be 7
        (Get-Snapshot $fake) | Should -Be $before
        $writes = $fake.State.Writes.Count
        $second = Invoke-LabMigrationUndo -Directory $fake.Directory -JournalPath $path
        $second.Restored | Should -Be 0
        $fake.State.Writes.Count | Should -Be $writes
    }
    It 'puts the memberships back that the migration removed, and only if the group still exists' {
        $fake = Build-SeededDirectory
        $path = Get-JournalPath
        $null = Invoke-Migration $fake $path
        $fake.State.Groups.Remove('LEG-Ops')
        $undo = Invoke-LabMigrationUndo -Directory $fake.Directory -JournalPath $path
        @((& $fake.Find 'old.mramos').Groups | Sort-Object) | Should -Be @('LEG-Staff')
        ($undo.Rows | Where-Object Source -EQ 'old.mramos').Status | Should -Be 'Unverified'
    }
}

Describe 'a migration and its undo over random worlds' {
    It 'leaves the directory exactly as it was after an undo, and verifies every account it reports moved, in <seeds> seeded worlds' -ForEach @(@{ seeds = 40 }) {
        $bad = New-Object System.Collections.Generic.List[string]
        foreach ($world in 1..$seeds) {
            $null = Get-Random -SetSeed (1000 + $world)
            $fake = Build-FakeDirectory
            foreach ($ou in 'Old/Staff', 'New/Staff', 'Old/Other') { $fake.State.Ous[$ou] = $true }
            $groupCount = 2 + (Get-Random -Maximum 4)
            foreach ($g in 1..$groupCount) { $fake.State.Groups["OLD-$g"] = $true; if ((Get-Random -Maximum 5) -ne 0) { $fake.State.Groups["NEW-$g"] = $true } }
            $userCount = 3 + (Get-Random -Maximum 12)
            $users = New-Object System.Collections.Generic.List[object]
            foreach ($n in 1..$userCount) {
                $groups = @(1..$groupCount | Where-Object { (Get-Random -Maximum 3) -eq 0 } | ForEach-Object { "OLD-$_" })
                if ((Get-Random -Maximum 6) -eq 0) { $groups += 'EXTRA' }
                $manager = ''
                if ($n -gt 1 -and (Get-Random -Maximum 2) -eq 0) { $manager = "old$(1 + (Get-Random -Maximum ($n - 1)))" }
                Add-FakeUser -Fake $fake -Sam "old$n" -Name "Person $n" -Ou 'Old/Staff' -Upn "old$n@d.test" -Enabled ((Get-Random -Maximum 5) -ne 0) -Title "T$(Get-Random -Maximum 9)" -Department "D$(Get-Random -Maximum 4)" -Group $groups -ManagerSam $manager
                $users.Add([pscustomobject]@{ Source = "old$n"; Target = "new$n"; TargetOu = ''; TargetUpn = '' })
            }
            if ((Get-Random -Maximum 3) -eq 0) { Add-FakeUser -Fake $fake -Sam 'new2' -Name 'Someone Else' -Ou 'New/Staff' }
            if ((Get-Random -Maximum 3) -eq 0) { Add-FakeUser -Fake $fake -Sam 'bystander' -Name 'Person 3' -Ou 'New/Staff' }
            $map = [pscustomobject]@{ SourceOu = 'Old/Staff'; TargetOu = 'New/Staff'; RemoveSourceGroups = ((Get-Random -Maximum 2) -eq 0); Sha256 = ''; Users = @($users.ToArray()); Groups = @(1..$groupCount | ForEach-Object { [pscustomobject]@{ Source = "OLD-$_"; Target = "NEW-$_" } }) }
            $path = Get-JournalPath
            $before = Get-Snapshot $fake
            $bystander = @($fake.State.Users | Where-Object { $_.Sam -in 'new2', 'bystander' } | ForEach-Object { '{0}|{1}' -f $_.Sam, $_.Ou })
            $run = Invoke-Migration -Fake $fake -Journal $path -Map $map
            $moved = @($run.Journal.Entries | Where-Object State -EQ 'Applied')
            if ($run.Report.Verified -ne $moved.Count) { $bad.Add("world ${world}: $($moved.Count) moved but $($run.Report.Verified) Verified") }
            if ($run.Report.Mismatch -ne 0 -or $run.Report.Missing -ne 0) { $bad.Add("world ${world}: a moved account read back wrong") }
            if ($run.Report.Verified + $run.Report.Conflict -ne $userCount) { $bad.Add("world ${world}: $($run.Report.Verified) Verified and $($run.Report.Conflict) Conflict do not add up to $userCount") }
            $undo = Invoke-LabMigrationUndo -Directory $fake.Directory -JournalPath $path
            if ($undo.Restored -ne $moved.Count -or $undo.Unverified -ne 0) { $bad.Add("world ${world}: undo restored $($undo.Restored) of $($moved.Count)") }
            if (((Get-Snapshot $fake) -join "`n") -ne ($before -join "`n")) { $bad.Add("world ${world}: the directory differs from its start after the undo") }
            $after = @($fake.State.Users | Where-Object { $_.Sam -in 'new2', 'bystander' } | ForEach-Object { '{0}|{1}' -f $_.Sam, $_.Ou })
            if (($after -join ';') -ne ($bystander -join ';')) { $bad.Add("world ${world}: an account the migration never named changed") }
        }
        $bad | Should -HaveCount 0
    }
}
