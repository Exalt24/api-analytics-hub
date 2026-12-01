#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# LIFESPAN: permanent (part of the Windows lab's Active Directory migration; kept with the lab)
# LOCAL ONLY: the Active Directory migration against the running Windows Server guest: seed a legacy OU tree, the dry run, the apply with its journal, the read-back report, a conflict resolved and a second
# apply, drift, and the undo. Every fact is also read from Active Directory by this test's own cmdlets, not only from the script's report. Run with: ./lab/Invoke-WindowsLab.ps1 -Phase Verify
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', '')]
param(
    [Parameter(Mandatory)]$Session,
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][securestring]$Password,
    [string]$LogDirectory
)

BeforeAll {
    function Invoke-Migration([string]$Mode) {
        Invoke-Command -Session $Session -ScriptBlock { & 'C:\LabKit\guest\Migration.ps1' -SeedPath 'C:\LabKit\data\lab_migration_seed.json' -MapPath 'C:\LabKit\data\lab_migration.yaml' -Mode $using:Mode }
    }
    function Read-Ad([scriptblock]$Script) { Invoke-Command -Session $Session -ScriptBlock $Script }
    $null = Invoke-Migration 'Unseed'
    $null = Invoke-Migration 'Seed'
    # What the legacy accounts look like before anything moves, read straight from Active Directory.
    $script:before = Read-Ad {
        Get-ADUser -Filter * -SearchBase 'OU=LegacyCorp,DC=lab,DC=test' -Properties Title, Department, Description, Enabled, Manager, MemberOf, UserPrincipalName | Sort-Object SamAccountName | ForEach-Object {
            $mgr = if ($_.Manager) { (Get-ADUser $_.Manager).SamAccountName } else { '' }
            $groups = (@($_.MemberOf) | ForEach-Object { (($_ -split ',')[0]).Substring(3) } | Sort-Object) -join ';'
            '{0}|{1}|{2}|{3}|{4}|{5}|{6}|{7}|{8}' -f $_.SamAccountName, $_.UserPrincipalName, (($_.DistinguishedName -split ',')[1]), $_.Enabled, $_.Title, $_.Department, $_.Description, $mgr, $groups
        }
    }
}

Describe 'the seeded legacy directory' {
    It 'has ten legacy accounts, two planted accounts in the target OU, five of the six target groups and the manager links' {
        @($script:before).Count | Should -Be 10
        $n = Read-Ad { @(Get-ADUser -Filter * -SearchBase 'OU=NewCorp,DC=lab,DC=test').Count }
        $n | Should -Be 2
        $groups = Read-Ad { @(Get-ADGroup -Filter "Name -like 'NEW-*'" | ForEach-Object Name | Sort-Object) -join ',' }
        $groups | Should -Be 'NEW-Ops,NEW-Sales,NEW-Staff,NEW-Support'
        ($script:before | Where-Object { $_ -like 'old.jnavarro|*' }) | Should -BeLike '*|old.mramos|*'
    }
}

Describe 'the dry run' {
    It 'lists seven moves and three conflicts, each by its kind, and changes nothing' {
        $r = Invoke-Migration 'Plan'
        $r.Changed | Should -BeFalse
        $r.Outcome | Should -Be 'Conflicts'
        @($r.Rows | Where-Object Status -EQ 'Ready').Count | Should -Be 7
        $conflicts = @($r.Rows | Where-Object Status -EQ 'Conflict')
        $conflicts.Count | Should -Be 3
        (@($conflicts | Where-Object Source -EQ 'old.vmanalo').Conflicts -join ' ') | Should -BeLike '*SamClash*'
        (@($conflicts | Where-Object Source -EQ 'old.nespino').Conflicts -join ' ') | Should -BeLike '*TargetGroupMissing: the group NEW-Finance*'
        (@($conflicts | Where-Object Source -EQ 'old.rquiambao').Conflicts -join ' ') | Should -BeLike "*NameClash*'Rey Quiambao'*"
        (Read-Ad { @(Get-ADUser -Filter * -SearchBase 'OU=LegacyCorp,DC=lab,DC=test').Count }) | Should -Be 10
        (Read-Ad { @(Get-ADUser -Filter * -SearchBase 'OU=NewCorp,DC=lab,DC=test').Count }) | Should -Be 2
    }
}

Describe 'the first apply' {
    BeforeAll { $script:first = Invoke-Migration 'Apply' }
    It 'reports seven Verified, three Conflict left untouched, nothing Mismatch or Missing, and the run Incomplete' {
        $script:first.Report.Verified | Should -Be 7
        $script:first.Report.Conflict | Should -Be 3
        $script:first.Report.Mismatch | Should -Be 0
        $script:first.Report.Missing | Should -Be 0
        $script:first.Outcome | Should -Be 'Incomplete'
    }
    It 'has moved seven accounts into NewCorp/Staff under their new names and principal names, read from Active Directory' {
        $rows = Read-Ad { Get-ADUser -Filter * -SearchBase 'OU=Staff,OU=NewCorp,DC=lab,DC=test' | Sort-Object SamAccountName | ForEach-Object { '{0}|{1}' -f $_.SamAccountName, $_.UserPrincipalName } }
        @($rows).Count | Should -Be 9
        $rows | Should -Contain 'mramos|mramos@lab.test'
        $rows | Should -Contain 'pdizon|pdizon@lab.test'
        $rows | Should -Contain 'tabad|tabad@lab.test'
        $rows | Should -Contain 'vmanalo|vmanalo@lab.test'
        (Read-Ad { @(Get-ADUser -Filter "SamAccountName -like 'old.*'").Count }) | Should -Be 3
    }
    It 'has re-created the memberships in the target groups and removed the legacy ones, and kept the group the mapping does not know' {
        $groups = Read-Ad {
            'mramos', 'pdizon', 'tabad' | ForEach-Object { $sam = $_; "$sam=" + ((@((Get-ADUser $sam -Properties MemberOf).MemberOf) | ForEach-Object { (($_ -split ',')[0]).Substring(3) } | Sort-Object) -join ';') }
        }
        $groups | Should -Contain 'mramos=NEW-Ops;NEW-Staff'
        $groups | Should -Contain 'pdizon=LEG-Extra;NEW-Sales;NEW-Staff'
        $groups | Should -Contain 'tabad=NEW-Staff'
    }
    It 'kept the attributes, the disabled flag and the manager link through the move and the rename' {
        $rows = Read-Ad {
            'jnavarro', 'lsoriano', 'tabad' | ForEach-Object { $u = Get-ADUser $_ -Properties Title, Department, Description, Enabled, Manager; '{0}|{1}|{2}|{3}|{4}|{5}' -f $u.SamAccountName, $u.Title, $u.Department, $u.Description, $u.Enabled, (Get-ADUser $u.Manager).SamAccountName }
        }
        $rows | Should -Contain 'jnavarro|Operations Analyst|Operations|lab-migration-seed|True|mramos'
        $rows | Should -Contain 'lsoriano|Sales Representative|Sales|lab-migration-seed|True|pdizon'
        $rows | Should -Contain 'tabad|Former Intern|Operations|lab-migration-seed|False|mramos'
        $script:first.Journal.Entries | Where-Object { $_.ManagerRepointed } | Should -BeNullOrEmpty
    }
    It 'left the three conflicting accounts and the two planted ones exactly where they were' {
        $rows = Read-Ad { 'old.vmanalo', 'old.nespino', 'old.rquiambao', 'rey.q' | ForEach-Object { $u = Get-ADUser $_; '{0}|{1}' -f $u.SamAccountName, (($u.DistinguishedName -split ',')[1]) } }
        $rows | Should -Contain 'old.vmanalo|OU=Staff'
        (Read-Ad { (Get-ADUser 'old.vmanalo').DistinguishedName }) | Should -BeLike '*OU=LegacyCorp*'
        (Read-Ad { (Get-ADUser 'old.nespino').DistinguishedName }) | Should -BeLike '*OU=LegacyCorp*'
        (Read-Ad { (Get-ADUser 'old.rquiambao').DistinguishedName }) | Should -BeLike '*OU=LegacyCorp*'
        (Read-Ad { (Get-ADUser 'rey.q').DistinguishedName }) | Should -BeLike '*OU=NewCorp*'
        (Read-Ad { (Get-ADUser 'old.nespino' -Properties MemberOf).MemberOf.Count }) | Should -Be 2
    }
    It 'does nothing when it is run again while the conflicts remain' {
        $again = Invoke-Migration 'Apply'
        $again.Changed | Should -BeFalse
        $again.Report.Verified | Should -Be 7
        $again.Report.AlreadyMigrated | Should -Be 7
        $again.Report.Conflict | Should -Be 3
    }
}

Describe 'the conflicts resolved and the second apply' {
    It 'migrates the other three once the group exists and the clashing accounts are gone, and reports ten Verified and the run Complete' {
        Read-Ad {
            New-ADGroup -Name 'NEW-Finance' -SamAccountName 'NEW-Finance' -GroupScope Global -GroupCategory Security -Path 'OU=Groups,OU=NewCorp,DC=lab,DC=test' -Description 'lab-migration-seed'
            Remove-ADUser -Identity 'vmanalo' -Confirm:$false
            Remove-ADUser -Identity 'rey.q' -Confirm:$false
        }
        $plan = Invoke-Migration 'Plan'
        @($plan.Rows | Where-Object Status -EQ 'Ready').Count | Should -Be 3
        @($plan.Rows | Where-Object Status -EQ 'AlreadyMigrated').Count | Should -Be 7
        $r = Invoke-Migration 'Apply'
        $r.Report.Verified | Should -Be 10
        $r.Report.Conflict | Should -Be 0
        $r.Outcome | Should -Be 'Complete'
        (Read-Ad { @(Get-ADUser -Filter * -SearchBase 'OU=LegacyCorp,DC=lab,DC=test').Count }) | Should -Be 0
        (Read-Ad { @((Get-ADUser 'nespino' -Properties MemberOf).MemberOf | ForEach-Object { (($_ -split ',')[0]).Substring(3) } | Sort-Object) -join ';' }) | Should -Be 'NEW-Finance;NEW-Staff'
    }
}

Describe 'drift after the migration' {
    It 'names an account whose title was changed by hand as Mismatch, and a deleted one as Missing' {
        Read-Ad { Set-ADUser -Identity 'mramos' -Title 'Intern' }
        try {
            $r = Invoke-Migration 'Check'
            $r.Outcome | Should -Be 'Incomplete'
            $row = @($r.Report.Rows | Where-Object Target -EQ 'mramos')
            $row.Status | Should -Be 'Mismatch'
            ($row.Differences -join ' | ') | Should -BeLike "Title is 'Intern', expected 'Operations Lead'*"
        }
        finally { Read-Ad { Set-ADUser -Identity 'mramos' -Title 'Operations Lead' } }
        (Invoke-Migration 'Check').Outcome | Should -Be 'Complete'
    }
}

Describe 'the undo' {
    It 'returns only the accounts the journal names: an account made by hand in the target OU stays, and one moved since is skipped' {
        Read-Ad {
            New-ADUser -SamAccountName 'handmade' -Name 'Hand Made' -Path 'OU=Staff,OU=NewCorp,DC=lab,DC=test' -Description 'created by hand' -Enabled $false
            Move-ADObject -Identity (Get-ADUser 'rflores').DistinguishedName -TargetPath 'OU=Groups,OU=NewCorp,DC=lab,DC=test'
        }
        $undo = Invoke-Migration 'Undo'
        $undo.Summary | Should -BeLike 'undo: 9 Restored (read back), 1 Skipped, 0 Unverified'
        ($undo.Rows | Where-Object Source -EQ 'old.rflores').Status | Should -Be 'Skipped'
        (Read-Ad { (Get-ADUser 'handmade').DistinguishedName }) | Should -BeLike '*OU=Staff,OU=NewCorp*'
        (Read-Ad { (Get-ADUser 'rflores').DistinguishedName }) | Should -BeLike '*OU=Groups,OU=NewCorp*'
    }
    It 'puts the nine restored accounts back exactly as Active Directory had them before the migration' {
        $after = Read-Ad {
            Get-ADUser -Filter * -SearchBase 'OU=LegacyCorp,DC=lab,DC=test' -Properties Title, Department, Description, Enabled, Manager, MemberOf, UserPrincipalName | Sort-Object SamAccountName | ForEach-Object {
                $mgr = if ($_.Manager) { (Get-ADUser $_.Manager).SamAccountName } else { '' }
                $groups = (@($_.MemberOf) | ForEach-Object { (($_ -split ',')[0]).Substring(3) } | Sort-Object) -join ';'
                '{0}|{1}|{2}|{3}|{4}|{5}|{6}|{7}|{8}' -f $_.SamAccountName, $_.UserPrincipalName, (($_.DistinguishedName -split ',')[1]), $_.Enabled, $_.Title, $_.Department, $_.Description, $mgr, $groups
            }
        }
        @($after).Count | Should -Be 9
        foreach ($line in $after) { $script:before | Should -Contain $line }
    }
    It 'removes everything the seed made, and nothing the lab built before' {
        $null = Read-Ad { Remove-ADUser -Identity 'handmade' -Confirm:$false; Remove-ADUser -Identity 'rflores' -Confirm:$false }
        $r = Invoke-Migration 'Unseed'
        $r.Outcome | Should -Be 'Complete'
        $r.Summary | Should -BeLike '*0 seeded account(s) and 0 seeded OU(s) remaining'
        (Read-Ad { @(Get-ADOrganizationalUnit -Filter "Name -eq 'LegacyCorp' -or Name -eq 'NewCorp'").Count }) | Should -Be 0
        (Read-Ad { @(Get-ADOrganizationalUnit -Filter "Name -eq 'LabCorp'").Count }) | Should -Be 1
    }
}
