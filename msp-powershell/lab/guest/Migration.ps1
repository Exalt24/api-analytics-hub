# LIFESPAN: permanent (part of the Windows lab's Active Directory migration; kept with the lab)
# Runs INSIDE the guest. Seeds a legacy OU tree with staff and groups, then runs the Active Directory migration engine (AdMigration.Lib.ps1) against the real directory.
#   -Mode Seed    creates the OUs, groups and accounts of lab_migration_seed.json that are missing (refuses while a journal holds moves that were not undone)
#   -Mode Plan    the dry run: reads Active Directory and lists every planned move and every conflict, changes nothing
#   -Mode Apply   plans, moves what is Ready, re-creates the group memberships in the target groups, journals every step, then reads every moved account back and reports
#   -Mode Check   reads only: reads every journaled account back and compares it with what it should read as
#   -Mode Undo    returns only what the journal says was moved, then reads each account back
#   -Mode Unseed  removes everything the seed made (found by the tag in its description) and the journal, then reads back what remains
# The completion report counts only facts read back from Active Directory after the work. Initial passwords are random, never shown or stored, and every seeded user must change the password at the first sign-in.
[CmdletBinding()]
[OutputType([pscustomobject])]
param(
    [Parameter(Mandatory)][string]$SeedPath,
    [Parameter(Mandatory)][string]$MapPath,
    [ValidateSet('Seed', 'Plan', 'Apply', 'Check', 'Undo', 'Unseed')][string]$Mode = 'Plan',
    [string]$JournalPath = 'C:\LabState\ad-migration-journal.json'
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'AdMigration.Lib.ps1')
Import-Module ActiveDirectory
$domainDn = (Get-ADDomain).DistinguishedName

function ConvertTo-MigrationDn {
    param([string]$Path)
    $parts = @($Path.Split('/'))
    [array]::Reverse($parts)
    return ((@($parts | ForEach-Object { "OU=$_" }) -join ',') + ',' + $domainDn)
}
function ConvertTo-MigrationOuPath {
    param([string]$DistinguishedName)
    $ouParts = @(($DistinguishedName -split '(?<!\\),') | Where-Object { $_ -like 'OU=*' } | ForEach-Object { $_.Substring(3) })
    [array]::Reverse($ouParts)
    return ($ouParts -join '/')
}
function ConvertTo-MigrationGroupName {
    param([string]$DistinguishedName)
    return ((($DistinguishedName -split '(?<!\\),')[0]).Substring(3) -replace '\\,', ',')
}
function Get-MigrationRandomSecret {
    $alphabet = 'abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $secure = New-Object System.Security.SecureString
    foreach ($b in $bytes) { $secure.AppendChar($alphabet[$b % $alphabet.Length]) }
    foreach ($c in '-9!Qz'.ToCharArray()) { $secure.AppendChar($c) }
    $secure.MakeReadOnly()
    return $secure
}
function ConvertTo-MigrationUserState {
    param($User)
    $managerSam = ''
    if ($User.Manager) {
        $m = Get-ADUser -Identity $User.Manager -ErrorAction SilentlyContinue
        if ($m) { $managerSam = [string]$m.SamAccountName }
    }
    [pscustomobject]@{
        Sam = [string]$User.SamAccountName; Upn = [string]$User.UserPrincipalName; Name = [string]$User.Name; Ou = (ConvertTo-MigrationOuPath -DistinguishedName $User.DistinguishedName)
        Enabled = [bool]$User.Enabled; Title = [string]$User.Title; Department = [string]$User.Department; Description = [string]$User.Description; ManagerSam = $managerSam
        Groups = @(@($User.MemberOf) | ForEach-Object { ConvertTo-MigrationGroupName -DistinguishedName $_ })
    }
}
$props = 'Title', 'Department', 'Description', 'Enabled', 'Manager', 'UserPrincipalName', 'MemberOf'
$directory = @{
    GetUser     = { param($Sam) $u = Get-ADUser -Filter "SamAccountName -eq '$Sam'" -Properties $props -ErrorAction SilentlyContinue; if ($u) { ConvertTo-MigrationUserState -User $u } else { $null } }
    FindUpn     = { param($Upn) $u = Get-ADUser -Filter "UserPrincipalName -eq '$Upn'" -Properties $props -ErrorAction SilentlyContinue; if ($u) { ConvertTo-MigrationUserState -User $u } else { $null } }
    FindName    = { param($Ou, $Name) $n = $Name.Replace("'", "''"); $u = Get-ADUser -SearchBase (ConvertTo-MigrationDn -Path $Ou) -SearchScope OneLevel -Filter "Name -eq '$n'" -Properties $props -ErrorAction SilentlyContinue; if ($u) { ConvertTo-MigrationUserState -User $u } else { $null } }
    OuExists    = { param($Ou) [bool](Get-ADOrganizationalUnit -Filter "distinguishedName -eq '$(ConvertTo-MigrationDn -Path $Ou)'" -ErrorAction SilentlyContinue) }
    GroupExists = { param($Group) [bool](Get-ADGroup -Filter "Name -eq '$Group'" -ErrorAction SilentlyContinue) }
    MoveUser    = { param($Sam, $Ou) $u = Get-ADUser -Filter "SamAccountName -eq '$Sam'"; Move-ADObject -Identity $u.DistinguishedName -TargetPath (ConvertTo-MigrationDn -Path $Ou) }
    SetIdentity = { param($Sam, $NewSam, $NewUpn) $u = Get-ADUser -Filter "SamAccountName -eq '$Sam'"; if ($NewUpn) { Set-ADUser -Identity $u.DistinguishedName -SamAccountName $NewSam -UserPrincipalName $NewUpn } else { Set-ADUser -Identity $u.DistinguishedName -SamAccountName $NewSam } }
    SetManager  = { param($Sam, $ManagerSam) $u = Get-ADUser -Filter "SamAccountName -eq '$Sam'"; if ($ManagerSam) { Set-ADUser -Identity $u.DistinguishedName -Manager (Get-ADUser -Filter "SamAccountName -eq '$ManagerSam'").DistinguishedName } else { Set-ADUser -Identity $u.DistinguishedName -Clear Manager } }
    AddMember   = { param($Group, $Sam) Add-ADGroupMember -Identity (Get-ADGroup -Filter "Name -eq '$Group'") -Members (Get-ADUser -Filter "SamAccountName -eq '$Sam'") }
    RemoveMember = { param($Group, $Sam) Remove-ADGroupMember -Identity (Get-ADGroup -Filter "Name -eq '$Group'") -Members (Get-ADUser -Filter "SamAccountName -eq '$Sam'") -Confirm:$false }
}

function Get-MigrationPlanSummary {
    param($Plan)
    @($Plan.Rows | ForEach-Object { [pscustomobject]@{ Source = $_.Source; Target = $_.Target; Status = $_.Status; TargetOu = $_.TargetOu; TargetUpn = $_.TargetUpn; Conflicts = @($_.Conflicts); Notices = @($_.Notices); GroupAdds = @($_.GroupAdds); GroupRemoves = @($_.GroupRemoves) } })
}

$null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $JournalPath)
$result = $null
if ($Mode -eq 'Seed' -or $Mode -eq 'Unseed') {
    $seed = Read-LabMigrationSeed -Path $SeedPath
    $tag = $seed.Tag
    $done = New-Object System.Collections.Generic.List[string]
    if ($Mode -eq 'Seed') {
        $journal = Read-LabMigrationJournal -Path $JournalPath
        $open = @($journal.Entries | Where-Object { $_.State -ne 'Undone' }).Count
        if ($open -gt 0) { throw "The journal holds $open migrated account(s) that were not undone: run -Mode Undo or -Mode Unseed before seeding again." }
        foreach ($ou in $seed.Ous) {
            $dn = ConvertTo-MigrationDn -Path $ou
            if (-not (Get-ADOrganizationalUnit -Filter "distinguishedName -eq '$dn'" -ErrorAction SilentlyContinue)) {
                $leaf = $ou.Split('/')[-1]
                $parent = if ($ou.Contains('/')) { ConvertTo-MigrationDn -Path $ou.Substring(0, $ou.LastIndexOf('/')) } else { $domainDn }
                New-ADOrganizationalUnit -Name $leaf -Path $parent -ProtectedFromAccidentalDeletion $false -Description $tag
                $done.Add("ou $ou")
            }
        }
        foreach ($g in $seed.Groups) {
            if (-not (Get-ADGroup -Filter "Name -eq '$($g.name)'" -ErrorAction SilentlyContinue)) {
                New-ADGroup -Name $g.name -SamAccountName $g.name -GroupScope $g.scope -GroupCategory Security -Path (ConvertTo-MigrationDn -Path $g.ou) -Description $tag
                $done.Add("group $($g.name)")
            }
        }
        foreach ($u in $seed.Users) {
            if (-not (Get-ADUser -Filter "SamAccountName -eq '$($u.Sam)'" -ErrorAction SilentlyContinue)) {
                New-ADUser -SamAccountName $u.Sam -Name $u.Name -GivenName $u.GivenName -Surname $u.Surname -DisplayName $u.Name -UserPrincipalName $u.Upn -Title $u.Title -Department $u.Department `
                    -Description $tag -Path (ConvertTo-MigrationDn -Path $u.Ou) -AccountPassword (Get-MigrationRandomSecret) -ChangePasswordAtLogon $true -Enabled $u.Enabled
                $done.Add("user $($u.Sam)")
            }
        }
        foreach ($u in @($seed.Users | Where-Object { $_.ManagerSam })) {
            $manager = Get-ADUser -Filter "SamAccountName -eq '$($u.ManagerSam)'"
            $account = Get-ADUser -Filter "SamAccountName -eq '$($u.Sam)'"
            Set-ADUser -Identity $account.DistinguishedName -Manager $manager.DistinguishedName
        }
        foreach ($u in $seed.Users) {
            foreach ($groupName in $u.Groups) {
                $isMember = @(Get-ADGroupMember -Identity $groupName | Where-Object { $_.SamAccountName -eq $u.Sam }).Count -gt 0
                if (-not $isMember) { Add-ADGroupMember -Identity $groupName -Members $u.Sam; $done.Add("$($u.Sam) added to $groupName") }
            }
        }
        $seeded = @($seed.Users | Where-Object { Get-ADUser -Filter "SamAccountName -eq '$($_.Sam)'" -ErrorAction SilentlyContinue }).Count
        $summary = "seed: $($done.Count) change(s); read back $seeded of $(@($seed.Users).Count) accounts and $(@($seed.Groups | Where-Object { Get-ADGroup -Filter "Name -eq '$($_.name)'" -ErrorAction SilentlyContinue }).Count) of $(@($seed.Groups).Count) groups"
        $outcome = if ($seeded -eq @($seed.Users).Count) { 'Complete' } else { 'Incomplete' }
    }
    else {
        foreach ($root in 'LegacyCorp', 'NewCorp') {
            $rootDn = ConvertTo-MigrationDn -Path $root
            if (Get-ADOrganizationalUnit -Filter "distinguishedName -eq '$rootDn'" -ErrorAction SilentlyContinue) {
                foreach ($u in @(Get-ADUser -Filter * -SearchBase $rootDn -Properties Description | Where-Object { [string]$_.Description -eq $tag })) { Remove-ADUser -Identity $u -Confirm:$false; $done.Add("removed user $($u.SamAccountName)") }
                foreach ($g in @(Get-ADGroup -Filter * -SearchBase $rootDn -Properties Description | Where-Object { [string]$_.Description -eq $tag })) { Remove-ADGroup -Identity $g -Confirm:$false; $done.Add("removed group $($g.Name)") }
            }
        }
        foreach ($ou in @($seed.Ous | Sort-Object { $_.Split('/').Count } -Descending)) {
            $dn = ConvertTo-MigrationDn -Path $ou
            $found = Get-ADOrganizationalUnit -Filter "distinguishedName -eq '$dn'" -Properties Description -ErrorAction SilentlyContinue
            if ($found -and [string]$found.Description -eq $tag -and -not (Get-ADObject -Filter * -SearchBase $dn -SearchScope OneLevel)) { Remove-ADOrganizationalUnit -Identity $dn -Confirm:$false; $done.Add("removed ou $ou") }
        }
        if (Test-Path -LiteralPath $JournalPath) { Remove-Item -LiteralPath $JournalPath -Force; $done.Add('removed the journal') }
        $left = @($seed.Users | Where-Object { Get-ADUser -Filter "SamAccountName -eq '$($_.Sam)'" -ErrorAction SilentlyContinue }).Count
        $leftOu = @($seed.Ous | Where-Object { Get-ADOrganizationalUnit -Filter "distinguishedName -eq '$(ConvertTo-MigrationDn -Path $_)'" -ErrorAction SilentlyContinue }).Count
        $outcome = if ($left -eq 0 -and $leftOu -eq 0) { 'Complete' } else { 'Incomplete' }
        $summary = "unseed: removed $($done.Count) object(s); read back $left seeded account(s) and $leftOu seeded OU(s) remaining"
    }
    $result = [pscustomobject]@{ Phase = 'Migration'; Mode = $Mode; Changed = ($done.Count -gt 0); Outcome = $outcome; Summary = $summary; Changes = $done.ToArray() }
}
else {
    $map = Read-LabMigrationMap -Path $MapPath
    if ($Mode -eq 'Plan') {
        $plan = Get-LabMigrationPlan -Map $map -Directory $directory
        $result = [pscustomobject]@{
            Phase = 'Migration'; Mode = 'Plan'; Changed = $false; Outcome = $(if ($plan.Conflict -eq 0) { 'Ready' } else { 'Conflicts' })
            Summary = "plan (nothing changed): $($plan.Ready) Ready, $($plan.AlreadyMigrated) AlreadyMigrated, $($plan.Conflict) Conflict of $(@($plan.Rows).Count) mapped account(s); map sha256 $($map.Sha256.Substring(0, 12))"
            Rows = (Get-MigrationPlanSummary -Plan $plan)
        }
    }
    elseif ($Mode -eq 'Apply') {
        $plan = Get-LabMigrationPlan -Map $map -Directory $directory
        $journal = Invoke-LabMigrationApply -Plan $plan -Map $map -Directory $directory -JournalPath $JournalPath
        $comparison = @(Compare-LabMigrationState -Journal $journal -Directory $directory)
        $report = Get-LabMigrationReport -Comparison $comparison -PlanRow $plan.Rows
        $moved = @($journal.Entries | Where-Object { $_.State -eq 'Applied' })
        $result = [pscustomobject]@{
            Phase = 'Migration'; Mode = 'Apply'; Changed = ($plan.Ready -gt 0); Outcome = $report.Outcome
            Summary = "apply $($report.Outcome): $($report.Verified) Verified, $($report.Mismatch) Mismatch, $($report.Missing) Missing, $($report.Conflict) Conflict (skipped, not touched), $($report.AlreadyMigrated) AlreadyMigrated; $($plan.Ready) moved this run, $(@($moved | Where-Object { $_.ManagerRepointed }).Count) manager link(s) re-pointed, $(@($journal.Entries | Where-Object { $_.State -eq 'Failed' }).Count) failed"
            Plan = (Get-MigrationPlanSummary -Plan $plan); Report = $report; Journal = $journal
        }
    }
    elseif ($Mode -eq 'Check') {
        $plan = Get-LabMigrationPlan -Map $map -Directory $directory
        $journal = Read-LabMigrationJournal -Path $JournalPath
        $comparison = @(Compare-LabMigrationState -Journal $journal -Directory $directory)
        $report = Get-LabMigrationReport -Comparison $comparison -PlanRow $plan.Rows
        $result = [pscustomobject]@{
            Phase = 'Migration'; Mode = 'Check'; Changed = $false; Outcome = $report.Outcome
            Summary = "check $($report.Outcome): $($report.Verified) Verified, $($report.Mismatch) Mismatch, $($report.Missing) Missing, $($report.Conflict) Conflict, $($report.AlreadyMigrated) AlreadyMigrated"
            Plan = (Get-MigrationPlanSummary -Plan $plan); Report = $report
        }
    }
    else {
        $undo = Invoke-LabMigrationUndo -Directory $directory -JournalPath $JournalPath
        $result = [pscustomobject]@{
            Phase = 'Migration'; Mode = 'Undo'; Changed = ($undo.Restored -gt 0); Outcome = $(if ($undo.Unverified -eq 0) { 'Complete' } else { 'Incomplete' })
            Summary = "undo: $($undo.Restored) Restored (read back), $($undo.Skipped) Skipped, $($undo.Unverified) Unverified"
            Rows = $undo.Rows
        }
    }
}
$result
