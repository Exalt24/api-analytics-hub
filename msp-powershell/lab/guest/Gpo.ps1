# Runs INSIDE the guest. Builds the OU tree in lab.json, sets the domain password and lockout policy, creates the GPOs with New-GPO and Set-GPRegistryValue, links them with New-GPLink,
# runs gpupdate /force and reads the effect back on this domain controller. Idempotent: a value that already matches is not written again.
[CmdletBinding()]
[OutputType([pscustomobject])]
param([Parameter(Mandatory)][string]$ConfigPath)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'LabConfig.Lib.ps1')
$config = Read-LabConfig -Path $ConfigPath
Import-Module ActiveDirectory, GroupPolicy
$domainDn = (Get-ADDomain).DistinguishedName
$actions = New-Object System.Collections.Generic.List[string]

function ConvertTo-LabDn {
    param([string]$Path)
    if ($Path -eq 'DOMAIN') { return $domainDn }
    if ($Path -eq 'Domain Controllers') { return "OU=Domain Controllers,$domainDn" }
    $parts = @($Path.Split('/'))
    [array]::Reverse($parts)
    return ((@($parts | ForEach-Object { "OU=$_" }) -join ',') + ',' + $domainDn)
}

# 1. The OU tree.
foreach ($ou in $config.ous) {
    $full = if ($ou.path) { "$($ou.path)/$($ou.name)" } else { [string]$ou.name }
    $dn = ConvertTo-LabDn -Path $full
    if (-not (Get-ADOrganizationalUnit -Filter "distinguishedName -eq '$dn'" -ErrorAction SilentlyContinue)) {
        New-ADOrganizationalUnit -Name $ou.name -Path (ConvertTo-LabDn -Path $(if ($ou.path) { $ou.path } else { 'DOMAIN' })) -ProtectedFromAccidentalDeletion $true
        $actions.Add("OU $full")
    }
}

# 2. The domain password and lockout policy (the account policies the Default Domain Policy carries).
$want = $config.passwordPolicy
$policy = Get-ADDefaultDomainPasswordPolicy
$wantValues = [ordered]@{
    MinPasswordLength = [int]$want.minPasswordLength; ComplexityEnabled = [bool]$want.complexityEnabled; PasswordHistoryCount = [int]$want.passwordHistoryCount
    MaxPasswordAge = [timespan]::FromDays([int]$want.maxPasswordAgeDays); MinPasswordAge = [timespan]::FromDays([int]$want.minPasswordAgeDays)
    LockoutThreshold = [int]$want.lockoutThreshold; LockoutDuration = [timespan]::FromMinutes([int]$want.lockoutDurationMinutes); LockoutObservationWindow = [timespan]::FromMinutes([int]$want.lockoutObservationMinutes)
}
$differs = @($wantValues.Keys | Where-Object { $policy.$_ -ne $wantValues[$_] })
$policyBefore = ($differs | ForEach-Object { "$_=$($policy.$_)" }) -join '; '
if ($differs.Count -gt 0) {
    Set-ADDefaultDomainPasswordPolicy -Identity (Get-ADDomain).DNSRoot @wantValues
    $actions.Add("password and lockout policy: changed $($differs -join ', ')")
}

# 3. The GPOs: created, filled with registry settings, linked.
foreach ($g in $config.gpos) {
    $gpo = Get-GPO -Name $g.name -ErrorAction SilentlyContinue
    if (-not $gpo) { $gpo = New-GPO -Name $g.name -Comment $g.comment; $actions.Add("GPO $($g.name)") }
    foreach ($s in $g.registry) {
        $type = $s.type
        $value = if ($type -eq 'DWord') { [int]$s.data } else { [string]$s.data }
        $now = Get-GPRegistryValue -Name $g.name -Key $s.key -ValueName $s.value -ErrorAction SilentlyContinue
        if ($null -eq $now -or [string]$now.Value -ne [string]$value) {
            $null = Set-GPRegistryValue -Name $g.name -Key $s.key -ValueName $s.value -Type $type -Value $value
            $actions.Add("$($g.name): $($s.value) = $value")
        }
    }
    foreach ($link in $g.links) {
        $target = ConvertTo-LabDn -Path $link
        $linked = @((Get-GPInheritance -Target $target).GpoLinks | Where-Object { $_.DisplayName -eq $g.name })
        if ($linked.Count -eq 0) { $null = New-GPLink -Name $g.name -Target $target -LinkEnabled Yes -Enforced No; $actions.Add("$($g.name) linked to $link") }
    }
}

# 4. Apply on this domain controller and read what took effect.
& gpupdate.exe /force /target:computer | Out-Null
$readEffect = {
    $rows = New-Object System.Collections.Generic.List[object]
    foreach ($g in $config.gpos | Where-Object { $_.links -contains 'DOMAIN' -or $_.links -contains 'Domain Controllers' }) {
        foreach ($s in $g.registry | Where-Object { $_.key -like 'HKLM\*' }) {
            $got = Get-ItemPropertyValue -Path ('Registry::' + $s.key) -Name $s.value -ErrorAction SilentlyContinue
            $rows.Add([pscustomobject]@{ Gpo = $g.name; Key = $s.key; Value = $s.value; Expected = [string]$s.data; Got = [string]$got; Status = $(if ([string]$got -eq [string]$s.data) { 'Verified' } else { 'NotApplied' }) })
        }
    }
    , $rows
}
# The policy lands a moment after gpupdate returns: read it every 2 seconds, for at most a minute, until every value shows.
$deadline = (Get-Date).AddSeconds(60)
do {
    $effect = & $readEffect
    $pending = @($effect | Where-Object { $_.Status -ne 'Verified' })
    if ($pending.Count -eq 0) { break }
    Start-Sleep -Seconds 2
} while ((Get-Date) -lt $deadline)
$resultant = (& gpresult.exe /scope computer /r 2>&1 | Out-String)
$applied = @([regex]::Matches($resultant, '(?ms)Applied Group Policy Objects\s*-+\s*(.*?)\r?\n\s*\r?\n') | ForEach-Object { $_.Groups[1].Value -split "`r?`n" } | ForEach-Object { $_.Trim() } | Where-Object { $_ })

# 5. The read back of the policy, the GPOs and their links, each from a fresh query.
$policyNow = Get-ADDefaultDomainPasswordPolicy
$links = @(foreach ($target in @($domainDn, "OU=Domain Controllers,$domainDn", (ConvertTo-LabDn -Path 'LabCorp/Servers'), (ConvertTo-LabDn -Path 'LabCorp/Workstations'))) {
        foreach ($l in (Get-GPInheritance -Target $target).GpoLinks) { [pscustomobject]@{ Target = $target; Gpo = $l.DisplayName; Enabled = [bool]$l.Enabled; Enforced = [bool]$l.Enforced; Order = $l.Order } }
    })
$reports = @{}
foreach ($g in $config.gpos) { $reports[$g.name] = (Get-GPOReport -Name $g.name -ReportType Html) }
$bad = @($effect | Where-Object { $_.Status -ne 'Verified' })
[pscustomobject]@{
    Phase = 'Gpo'; Changed = ($actions.Count -gt 0)
    Summary = "$(if ($actions.Count -eq 0) { 'unchanged' } else { $actions.Count.ToString() + ' change(s)' }); $($config.gpos.Count) GPOs, $(@($links).Count) links; $(@($effect | Where-Object { $_.Status -eq 'Verified' }).Count) of $($effect.Count) settings read back on the DC after gpupdate$(if ($bad.Count -gt 0) { ', NOT applied: ' + (($bad | ForEach-Object Value) -join ', ') })"
    Actions = $actions.ToArray()
    PasswordPolicyBefore = $policyBefore
    PasswordPolicy = [pscustomobject]@{
        MinPasswordLength = $policyNow.MinPasswordLength; ComplexityEnabled = $policyNow.ComplexityEnabled; PasswordHistoryCount = $policyNow.PasswordHistoryCount
        MaxPasswordAgeDays = $policyNow.MaxPasswordAge.TotalDays; MinPasswordAgeDays = $policyNow.MinPasswordAge.TotalDays
        LockoutThreshold = $policyNow.LockoutThreshold; LockoutDurationMinutes = $policyNow.LockoutDuration.TotalMinutes; LockoutObservationMinutes = $policyNow.LockoutObservationWindow.TotalMinutes
    }
    Links = $links; Effect = $effect.ToArray(); GpresultApplied = $applied; Reports = $reports
}
