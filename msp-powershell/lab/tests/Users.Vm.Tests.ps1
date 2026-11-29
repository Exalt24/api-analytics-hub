#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.5.0' }
# LOCAL ONLY: the seed users and groups, the drift check and the undo, against the running Windows Server guest. Run with: ./lab/Invoke-WindowsLab.ps1 -Phase Verify
[Diagnostics.CodeAnalysis.SuppressMessageAttribute('PSReviewUnusedParameter', '')]
param(
    [Parameter(Mandatory)]$Session,
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][securestring]$Password,
    [string]$LogDirectory
)

BeforeAll {
    function Invoke-UserSeed([string]$Mode) {
        Invoke-Command -Session $Session -ScriptBlock { & 'C:\LabKit\guest\Users.ps1' -ConfigPath 'C:\LabKit\data\lab.json' -CsvPath 'C:\LabKit\data\lab_users.csv' -Mode $using:Mode }
    }
    $null = Invoke-UserSeed 'Apply'
}

Describe 'the seed users, read back from Active Directory' {
    It 'reports every one of the ten users Verified and the run Complete' {
        $r = Invoke-UserSeed 'Check'
        $r.Outcome | Should -Be 'Complete'
        $r.Report.Verified | Should -Be 10
        $r.Report.Missing | Should -Be 0
        $r.Report.Mismatch | Should -Be 0
        $r.Report.Extra | Should -Be 0
    }
    It 'has the users in the right OU, with title and department, and the contractor disabled' {
        $rows = Invoke-Command -Session $Session -ScriptBlock { Get-ADUser -Filter * -SearchBase 'OU=LabCorp,DC=lab,DC=test' -Properties Title, Department, Enabled | Sort-Object SamAccountName | ForEach-Object { "$($_.SamAccountName)|$(($_.DistinguishedName -split ',')[1])|$($_.Title)|$($_.Department)|$($_.Enabled)" } }
        @($rows).Count | Should -Be 10
        $rows | Should -Contain 'dlim|OU=Users|Accountant|Finance|True'
        $rows | Should -Contain 'jdelrosario|OU=Disabled|Former Contractor|IT|False'
    }
    It 'has the four groups with the right members' {
        $m = Invoke-Command -Session $Session -ScriptBlock {
            'GG-IT', 'GG-Finance', 'GG-HR', 'DL-Share-Finance-RW' | ForEach-Object { $groupName = $_; "$groupName=" + ((Get-ADGroupMember -Identity $groupName | Sort-Object SamAccountName | ForEach-Object SamAccountName) -join ',') }
        }
        $m | Should -Contain 'GG-IT=amendoza,bsantos,creyes'
        $m | Should -Contain 'GG-Finance=dlim,egarcia,fvillanueva'
        $m | Should -Contain 'GG-HR=gtan,hcruz,ibautista'
        $m | Should -Contain 'DL-Share-Finance-RW=dlim,egarcia,fvillanueva'
    }
    It 'makes every enabled user change the password at the first sign-in' {
        $n = Invoke-Command -Session $Session -ScriptBlock { @(Get-ADUser -Filter * -SearchBase 'OU=LabCorp,DC=lab,DC=test' -Properties pwdLastSet, Enabled | Where-Object { $_.Enabled -and $_.pwdLastSet -eq 0 }).Count }
        $n | Should -Be 9
    }
}

Describe 'the apply run again' {
    It 'creates nothing and reports unchanged' {
        $r = Invoke-UserSeed 'Apply'
        $r.Changed | Should -BeFalse
        $r.Outcome | Should -Be 'Complete'
        $r.Changes | Should -HaveCount 0
    }
}

Describe 'drift' {
    It 'names a user deleted by hand as Missing, and Apply puts the user back' {
        Invoke-Command -Session $Session -ScriptBlock { Remove-ADUser -Identity 'gtan' -Confirm:$false }
        $r = Invoke-UserSeed 'Check'
        $r.Outcome | Should -Be 'Incomplete'
        ($r.Report.Rows | Where-Object SamAccountName -EQ 'gtan').Status | Should -Be 'Missing'
        $r.Report.Missing | Should -Be 1
        $fix = Invoke-UserSeed 'Apply'
        $fix.Outcome | Should -Be 'Complete'
        $fix.Changes | Should -Contain 'user gtan'
    }
    It 'names a user in the wrong group list as Mismatch, and Apply adds the membership back' {
        Invoke-Command -Session $Session -ScriptBlock { Remove-ADGroupMember -Identity 'GG-IT' -Members 'bsantos' -Confirm:$false }
        $row = (Invoke-UserSeed 'Check').Report.Rows | Where-Object SamAccountName -EQ 'bsantos'
        $row.Status | Should -Be 'Mismatch'
        $row.Differences[0] | Should -BeLike 'groups are*'
        (Invoke-UserSeed 'Apply').Outcome | Should -Be 'Complete'
    }
    It 'names a user moved to another OU as Mismatch, and Apply moves the user back' {
        Invoke-Command -Session $Session -ScriptBlock { Move-ADObject -Identity (Get-ADUser 'hcruz').DistinguishedName -TargetPath 'OU=Disabled,OU=LabCorp,DC=lab,DC=test' }
        ((Invoke-UserSeed 'Check').Report.Rows | Where-Object SamAccountName -EQ 'hcruz').Status | Should -Be 'Mismatch'
        $fix = Invoke-UserSeed 'Apply'
        $fix.Changes | Should -Contain 'moved hcruz to LabCorp/Users'
    }
    It 'names an account the seed made but the CSV no longer lists as Extra, and does not touch accounts the seed never made' {
        Invoke-Command -Session $Session -ScriptBlock {
            New-ADUser -SamAccountName 'strayuser' -Name 'Stray User' -Path 'OU=Users,OU=LabCorp,DC=lab,DC=test' -Description 'lab-seed seed 00000000' -Enabled $false
            New-ADUser -SamAccountName 'handmade' -Name 'Hand Made' -Path 'OU=Users,OU=LabCorp,DC=lab,DC=test' -Description 'created by hand' -Enabled $false
        }
        $r = Invoke-UserSeed 'Check'
        $r.Report.Extra | Should -Be 1
        ($r.Report.Rows | Where-Object Status -EQ 'Extra').SamAccountName | Should -Be 'strayuser'
        @($r.Report.Rows | Where-Object SamAccountName -EQ 'handmade') | Should -HaveCount 0
        Invoke-Command -Session $Session -ScriptBlock { Remove-ADUser -Identity 'strayuser' -Confirm:$false; Remove-ADUser -Identity 'handmade' -Confirm:$false }
        (Invoke-UserSeed 'Check').Outcome | Should -Be 'Complete'
    }
}

Describe 'undo' {
    It 'removes what the seed made, leaves nothing tagged behind, and a later apply rebuilds all of it' {
        $undo = Invoke-UserSeed 'Undo'
        $undo.Outcome | Should -Be 'Complete'
        $undo.Summary | Should -BeLike 'undo: removed 14 object(s); read back 0 seeded user(s) and 0 group(s) remaining'
        $left = Invoke-Command -Session $Session -ScriptBlock { @(Get-ADUser -Filter * -SearchBase 'OU=LabCorp,DC=lab,DC=test').Count }
        $left | Should -Be 0
        $again = Invoke-UserSeed 'Apply'
        $again.Outcome | Should -Be 'Complete'
        $again.Report.Verified | Should -Be 10
    }
}
