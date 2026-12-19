# Runs INSIDE the guest. Creates the groups of lab.json and the users of the seed CSV in Active Directory, checks drift, or undoes the seeding.
#   -Mode Apply  creates what is missing (groups, users, group memberships, OU placement) and ends with a Check
#   -Mode Check  reads only: compares what Active Directory holds with the CSV and reports each user as Verified, Missing, Mismatch or Extra (tagged by the seed but not in the CSV)
#   -Mode Undo   removes the users and groups the seed made (found by the tag in their description), then reads back what remains
# The completion report counts only facts read back from Active Directory after the work, the way the module's onboarding report does. Initial passwords are random, never shown or stored,
# and every seeded user must change the password at the first sign-in.
[CmdletBinding()]
[OutputType([pscustomobject])]
param(
    [Parameter(Mandatory)][string]$ConfigPath,
    [Parameter(Mandatory)][string]$CsvPath,
    [ValidateSet('Apply', 'Check', 'Undo')][string]$Mode = 'Apply'
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'LabConfig.Lib.ps1')
$config = Read-LabConfig -Path $ConfigPath
$users = @(Read-LabUserCsv -Path $CsvPath -Config $config)
$tag = [string]$config.seed.tag
Import-Module ActiveDirectory
$domain = Get-ADDomain
$domainDn = $domain.DistinguishedName
$seedHash = Get-LabFileHash -Path $CsvPath

function ConvertTo-LabDn {
    param([string]$Path)
    $parts = @($Path.Split('/'))
    [array]::Reverse($parts)
    return ((@($parts | ForEach-Object { "OU=$_" }) -join ',') + ',' + $domainDn)
}
function ConvertTo-LabOuPath {
    param([string]$DistinguishedName)
    $ouParts = @(($DistinguishedName -split '(?<!\\),') | Where-Object { $_ -like 'OU=*' } | ForEach-Object { $_.Substring(3) })
    [array]::Reverse($ouParts)
    return ($ouParts -join '/')
}
function Get-LabRandomSecret {
    $alphabet = 'abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $secure = New-Object System.Security.SecureString
    foreach ($b in $bytes) { $secure.AppendChar($alphabet[$b % $alphabet.Length]) }
    foreach ($c in '-9!Qz'.ToCharArray()) { $secure.AppendChar($c) }
    $secure.MakeReadOnly()
    return $secure
}
function Get-LabActualUser {
    $found = @(Get-ADUser -Filter * -SearchBase (ConvertTo-LabDn -Path 'LabCorp') -SearchScope Subtree -Properties Title, Department, Description, Enabled)
    foreach ($u in $found) {
        $groups = @(Get-ADPrincipalGroupMembership -Identity $u | Where-Object { $_.Name -in @($config.groups | ForEach-Object name) } | ForEach-Object Name)
        [pscustomobject]@{
            SamAccountName = $u.SamAccountName; Ou = (ConvertTo-LabOuPath -DistinguishedName $u.DistinguishedName); Enabled = [bool]$u.Enabled
            Title = [string]$u.Title; Department = [string]$u.Department; Groups = $groups
            Tag = $(if ([string]$u.Description -like "$tag*") { $tag } else { '' })
        }
    }
}

$done = New-Object System.Collections.Generic.List[string]
if ($Mode -eq 'Apply') {
    foreach ($g in $config.groups) {
        if (-not (Get-ADGroup -Filter "Name -eq '$($g.name)'" -ErrorAction SilentlyContinue)) {
            New-ADGroup -Name $g.name -SamAccountName $g.name -GroupScope $g.scope -GroupCategory Security -Path (ConvertTo-LabDn -Path $g.ou) -Description "$($g.description) [$tag]"
            $done.Add("group $($g.name)")
        }
    }
    foreach ($u in $users) {
        $existing = Get-ADUser -Filter "SamAccountName -eq '$($u.SamAccountName)'" -Properties Title, Department -ErrorAction SilentlyContinue
        $enabled = ($u.Ou -notlike '*/Disabled')
        if (-not $existing) {
            # The domain's complexity rule refuses a password that holds three letters in a row of the user's own name, which a random string now and then does by chance (the undo test of 2026-12-19 hit it
            # once). New-ADUser has already made the account by then, disabled and without a password, so that half-made account is removed and the same call is tried again with a new random
            # password, up to five times.
            for ($attempt = 1; $attempt -le 5; $attempt++) {
                try {
                    New-ADUser -SamAccountName $u.SamAccountName -Name $u.DisplayName -GivenName $u.GivenName -Surname $u.Surname -DisplayName $u.DisplayName `
                        -UserPrincipalName "$($u.SamAccountName)@$($domain.DNSRoot)" -Title $u.Title -Department $u.Department -Description "$tag seed $($seedHash.Substring(0, 8))" `
                        -Path (ConvertTo-LabDn -Path $u.Ou) -AccountPassword (Get-LabRandomSecret) -ChangePasswordAtLogon $true -Enabled $enabled
                    break
                }
                catch {
                    if ($attempt -ge 5 -or $_.Exception.Message -notmatch 'password does not meet') { throw }
                    $half = Get-ADUser -Filter "SamAccountName -eq '$($u.SamAccountName)'" -ErrorAction SilentlyContinue
                    if ($half) { Remove-ADUser -Identity $half -Confirm:$false }
                }
            }
            $done.Add("user $($u.SamAccountName)")
        }
        else {
            $wantDn = ConvertTo-LabDn -Path $u.Ou
            if ((ConvertTo-LabOuPath -DistinguishedName $existing.DistinguishedName) -ne $u.Ou) { Move-ADObject -Identity $existing.DistinguishedName -TargetPath $wantDn; $done.Add("moved $($u.SamAccountName) to $($u.Ou)") }
        }
        foreach ($groupName in $u.Groups) {
            $isMember = @(Get-ADGroupMember -Identity $groupName | Where-Object { $_.SamAccountName -eq $u.SamAccountName }).Count -gt 0
            if (-not $isMember) { Add-ADGroupMember -Identity $groupName -Members $u.SamAccountName; $done.Add("$($u.SamAccountName) added to $groupName") }
        }
    }
}
elseif ($Mode -eq 'Undo') {
    $tagged = @(Get-ADUser -Filter * -SearchBase (ConvertTo-LabDn -Path 'LabCorp') -Properties Description | Where-Object { [string]$_.Description -like "$tag*" })
    foreach ($u in $tagged) { Remove-ADUser -Identity $u -Confirm:$false; $done.Add("removed user $($u.SamAccountName)") }
    foreach ($g in $config.groups) {
        $grp = Get-ADGroup -Filter "Name -eq '$($g.name)'" -Properties Description -ErrorAction SilentlyContinue
        if ($grp -and ([string]$grp.Description).EndsWith("[$tag]")) { Remove-ADGroup -Identity $grp -Confirm:$false; $done.Add("removed group $($g.name)") }
    }
}

# The completion report: a fresh read, compared with the CSV. In Undo mode nothing should remain, which the leftover count shows.
$actual = @(Get-LabActualUser)
$comparison = @(Compare-LabUserState -Expected $users -Actual $actual -Tag $tag)
$report = Get-LabUserReport -Comparison $comparison
$groupsNow = @($config.groups | Where-Object { Get-ADGroup -Filter "Name -eq '$($_.name)'" -ErrorAction SilentlyContinue })
$leftover = @($actual | Where-Object { $_.Tag -eq $tag }).Count
if ($Mode -eq 'Undo') {
    $outcome = if ($leftover -eq 0 -and $groupsNow.Count -eq 0) { 'Complete' } else { 'Incomplete' }
    $summary = "undo: removed $($done.Count) object(s); read back $leftover seeded user(s) and $($groupsNow.Count) group(s) remaining"
}
else {
    $outcome = $report.Outcome
    $summary = "$Mode $($report.Outcome): $($report.Verified) of $($users.Count) users Verified, $($report.Missing) Missing, $($report.Mismatch) Mismatch, $($report.Extra) Extra; $($done.Count) change(s) made; seed sha256 $($seedHash.Substring(0, 12))"
}
[pscustomobject]@{
    Phase = 'Users'; Mode = $Mode; Changed = ($done.Count -gt 0); Outcome = $outcome; Summary = $summary; SeedSha256 = $seedHash
    Changes = $done.ToArray(); Report = $report
}
