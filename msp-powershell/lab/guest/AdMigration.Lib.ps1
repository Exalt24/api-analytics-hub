# LIFESPAN: permanent (part of the Windows lab's Active Directory migration; kept with the lab)
# The Active Directory migration engine of the Windows lab: read a mapping, plan every move and every conflict without changing anything, apply the moves and journal them, read each moved account back
# from the directory, and undo only what the journal says was moved. Nothing here talks to Windows. Every call to the directory goes through a "directory" hashtable of script blocks, so the guest script
# (Migration.ps1) hands it Active Directory cmdlets and the Pester tests that run on Linux in CI hand it an in-memory directory with defects that can be switched on. It is dot-sourced by both, so it sticks to
# syntax Windows PowerShell 5.1 accepts (no ternary, no null coalescing, no pipeline chains).
#
# What a migration is here: accounts move out of a source OU into a target OU in the same domain, and may be renamed (sAMAccountName and user principal name from the mapping). The memberships of the
# source groups are re-created in the mapped target groups and removed from the source groups, so a source group can be retired. Attributes (enabled flag, title, department, description) stay as they were and
# the manager link is read back and re-pointed at the migrated manager only when the read-back differs. What it is not: a move between two domains or two forests. That needs a second domain controller, trusts,
# SID history and password handling that this lab has none of, and nothing in this file claims it.
#
# The directory hashtable holds these script blocks (a user is the object Get-LabDirectoryUserState describes: Sam, Upn, Name, Ou as a path such as LegacyCorp/Staff, Enabled, Title, Department, Description,
# ManagerSam, Groups as names):
#   GetUser { param($Sam) }  FindUpn { param($Upn) }  FindName { param($Ou, $Name) }  OuExists { param($Ou) }  GroupExists { param($Group) }
#   MoveUser { param($Sam, $Ou) }  SetIdentity { param($Sam, $NewSam, $NewUpn) }  SetManager { param($Sam, $ManagerSam) }  AddMember { param($Group, $Sam) }  RemoveMember { param($Group, $Sam) }

$script:LabMigrationDirectoryKeys = @('GetUser', 'FindUpn', 'FindName', 'OuExists', 'GroupExists', 'MoveUser', 'SetIdentity', 'SetManager', 'AddMember', 'RemoveMember')

function Assert-LabMigrationDirectory {
    <#
    .SYNOPSIS
        Throws when the directory hashtable lacks one of the script blocks the migration calls.
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)][hashtable]$Directory)
    foreach ($key in $script:LabMigrationDirectoryKeys) {
        if (-not $Directory.ContainsKey($key) -or $Directory[$key] -isnot [scriptblock]) { throw "The directory has no '$key' script block." }
    }
}

function ConvertFrom-LabMigrationYaml {
    <#
    .SYNOPSIS
        Reads the one small shape of YAML the migration mapping uses, and refuses everything else with the line number.
    .DESCRIPTION
        Allowed: comment lines and trailing comments, the scalar keys sourceOu, targetOu and removeSourceGroups, a groups: block of "source: target" lines, and a users: block of list items
        ("- source: x" followed by indented "target:", "targetOu:" and "targetUpn:" lines). Values may be quoted. Refused, each with its own message: tabs, anchors and aliases, flow collections,
        block scalars, a key twice, a key this file does not use, a line indented in a way the shape does not have.
    .PARAMETER Text
        The YAML text.
    .OUTPUTS
        A hashtable with SourceOu, TargetOu, RemoveSourceGroups, Groups (an array of Source and Target) and Users (an array of Source, Target, TargetOu and TargetUpn).
    #>
    [CmdletBinding()]
    [OutputType([hashtable])]
    param([Parameter(Mandatory)][AllowEmptyString()][string]$Text)
    $result = @{ SourceOu = ''; TargetOu = ''; RemoveSourceGroups = $true; Groups = @(); Users = @() }
    $groups = New-Object System.Collections.Generic.List[object]
    $users = New-Object System.Collections.Generic.List[object]
    $seenTop = @{}
    $section = ''
    $current = $null
    $line = 0
    $scalar = {
        param([string]$Raw, [int]$At)
        $value = $Raw.Trim()
        if ($value -match '^&|^\*') { throw "line ${At}: anchors and aliases are not supported." }
        if ($value -match '^[\[{]') { throw "line ${At}: flow collections are not supported." }
        if ($value -match '^[|>]') { throw "line ${At}: block scalars are not supported." }
        if ($value -match '^"([^"]*)"\s*(#.*)?$') { return $Matches[1] }
        if ($value -match "^'([^']*)'\s*(#.*)?$") { return $Matches[1] }
        return (($value -replace '\s+#.*$', '').Trim())
    }
    foreach ($raw in ($Text -split "`r?`n")) {
        $line++
        if ($raw -match "`t") { throw "line ${line}: tabs are not allowed, indent with spaces." }
        if ($raw.Trim() -eq '' -or $raw.TrimStart().StartsWith('#')) { continue }
        $indent = $raw.Length - $raw.TrimStart().Length
        $body = $raw.Trim()
        if ($indent -eq 0) {
            if ($body -notmatch '^([A-Za-z]+):\s*(.*)$') { throw "line ${line}: expected 'key: value'." }
            $key = $Matches[1]
            $rest = $Matches[2]
            if ($seenTop.ContainsKey($key)) { throw "line ${line}: '$key' appears twice." }
            $seenTop[$key] = $true
            $section = ''
            $current = $null
            if ($key -eq 'groups' -or $key -eq 'users') {
                if (($rest -replace '\s+#.*$', '').Trim() -ne '') { throw "line ${line}: '$key' takes an indented block, not a value on its line." }
                $section = $key
            }
            elseif ($key -eq 'sourceOu') { $result.SourceOu = & $scalar $rest $line }
            elseif ($key -eq 'targetOu') { $result.TargetOu = & $scalar $rest $line }
            elseif ($key -eq 'removeSourceGroups') {
                $flag = & $scalar $rest $line
                if ($flag -notin 'true', 'false') { throw "line ${line}: removeSourceGroups must be true or false." }
                $result.RemoveSourceGroups = ($flag -eq 'true')
            }
            else { throw "line ${line}: the key '$key' is not part of the mapping (sourceOu, targetOu, removeSourceGroups, groups, users)." }
            continue
        }
        if ($section -eq 'groups') {
            if ($body -notmatch '^("[^"]+"|''[^'']+''|[^:#\s][^:#]*?)\s*:\s*(.+)$') { throw "line ${line}: expected 'source group: target group'." }
            $groupSource = (& $scalar $Matches[1] $line)
            $groupTarget = (& $scalar $Matches[2] $line)
            if (@($groups | Where-Object { $_.Source -eq $groupSource }).Count -gt 0) { throw "line ${line}: the source group '$groupSource' appears twice." }
            $groups.Add([pscustomobject]@{ Source = $groupSource; Target = $groupTarget })
            continue
        }
        if ($section -eq 'users') {
            if ($body.StartsWith('- ')) {
                $body = $body.Substring(2).Trim()
                $current = [ordered]@{ Source = ''; Target = ''; TargetOu = ''; TargetUpn = '' }
                $users.Add($current)
            }
            elseif ($null -eq $current) { throw "line ${line}: a user starts with '- source:'." }
            if ($body -notmatch '^([A-Za-z]+):\s*(.*)$') { throw "line ${line}: expected 'key: value' inside a user." }
            $userKey = $Matches[1]
            $map = @{ source = 'Source'; target = 'Target'; targetOu = 'TargetOu'; targetUpn = 'TargetUpn' }
            if (-not $map.ContainsKey($userKey)) { throw "line ${line}: a user has no key '$userKey' (source, target, targetOu, targetUpn)." }
            if ($current[$map[$userKey]] -ne '') { throw "line ${line}: '$userKey' appears twice in one user." }
            $current[$map[$userKey]] = & $scalar $Matches[2] $line
            continue
        }
        throw "line ${line}: an indented line outside the groups and users blocks."
    }
    $result.Groups = @($groups.ToArray())
    $result.Users = @($users.ToArray() | ForEach-Object { [pscustomobject]$_ })
    return $result
}

function Assert-LabMigrationMap {
    <#
    .SYNOPSIS
        Refuses a mapping that contradicts itself: an empty or repeated account name, a source or target OU that is not a path, a user principal name that is not name@domain, a group mapped twice.
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)]$Map)
    $problems = New-Object System.Collections.Generic.List[string]
    $ouPattern = '^[A-Za-z0-9][A-Za-z0-9 _-]*(/[A-Za-z0-9][A-Za-z0-9 _-]*)*$'
    if ([string]$Map.SourceOu -notmatch $ouPattern) { $problems.Add("sourceOu '$($Map.SourceOu)' is not an OU path such as LegacyCorp/Staff.") }
    if ($Map.TargetOu -and [string]$Map.TargetOu -notmatch $ouPattern) { $problems.Add("targetOu '$($Map.TargetOu)' is not an OU path such as NewCorp/Staff.") }
    if (@($Map.Users).Count -eq 0) { $problems.Add('The mapping lists no users.') }
    $sources = @{}
    $targets = @{}
    $position = 0
    foreach ($u in @($Map.Users)) {
        $position++
        foreach ($field in 'Source', 'Target') {
            if ([string]$u.$field -cnotmatch '^[a-z][a-z0-9._-]{1,19}$') { $problems.Add("user ${position}: '$($u.$field)' is not a valid account name for $($field.ToLower()) (2 to 20 lower case letters, digits, dot, underscore or hyphen, starting with a letter).") }
        }
        if ($sources.ContainsKey([string]$u.Source)) { $problems.Add("user ${position}: the source '$($u.Source)' appears twice.") }
        $sources[[string]$u.Source] = $true
        if ($targets.ContainsKey([string]$u.Target)) { $problems.Add("user ${position}: the target '$($u.Target)' appears twice.") }
        $targets[[string]$u.Target] = $true
        $ou = if ($u.TargetOu) { [string]$u.TargetOu } else { [string]$Map.TargetOu }
        if (-not $ou) { $problems.Add("user ${position}: '$($u.Source)' has no target OU and the mapping has no default.") }
        elseif ($ou -notmatch $ouPattern) { $problems.Add("user ${position}: the target OU '$ou' is not an OU path.") }
        if ($u.TargetUpn -and [string]$u.TargetUpn -notmatch '^[^@\s]+@[^@\s]+\.[^@\s]+$') { $problems.Add("user ${position}: the user principal name '$($u.TargetUpn)' is not name@domain.") }
    }
    $groupSources = @{}
    foreach ($g in @($Map.Groups)) {
        if (-not $g.Source -or -not $g.Target) { $problems.Add('A group mapping needs a source and a target name.') }
        if ($groupSources.ContainsKey([string]$g.Source)) { $problems.Add("the source group '$($g.Source)' is mapped twice.") }
        $groupSources[[string]$g.Source] = $true
    }
    if ($problems.Count -gt 0) { throw ("The migration mapping is refused:`n  " + ($problems -join "`n  ")) }
}

function Read-LabMigrationMap {
    <#
    .SYNOPSIS
        Reads a migration mapping from a YAML file, or from a users CSV with an optional group CSV, and refuses one that contradicts itself.
    .PARAMETER Path
        A .yaml or .yml file (the whole mapping), or a .csv with the columns Source, Target, TargetOu and TargetUpn (the last two may be empty).
    .PARAMETER GroupMapPath
        CSV only: a file with the columns SourceGroup and TargetGroup.
    .PARAMETER SourceOu
        CSV only: the source OU as a path such as LegacyCorp/Staff.
    .PARAMETER TargetOu
        CSV only: the default target OU for a row with no TargetOu of its own.
    .PARAMETER KeepSourceGroups
        CSV only: keep the source group memberships instead of removing them after the target ones are added.
    .OUTPUTS
        An object with SourceOu, TargetOu, RemoveSourceGroups, Groups, Users and Sha256 (of the file or files read, line endings read as LF).
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][string]$Path,
        [string]$GroupMapPath,
        [string]$SourceOu,
        [string]$TargetOu,
        [switch]$KeepSourceGroups
    )
    if (-not (Test-Path -LiteralPath $Path)) { throw "The migration mapping '$Path' does not exist." }
    $text = [System.IO.File]::ReadAllText($Path).Replace("`r`n", "`n")
    $hashText = $text
    if ($Path -match '\.ya?ml$') { $parsed = ConvertFrom-LabMigrationYaml -Text $text }
    elseif ($Path -match '\.csv$') {
        $rows = @(Import-Csv -LiteralPath $Path)
        $groupRows = @()
        if ($GroupMapPath) {
            if (-not (Test-Path -LiteralPath $GroupMapPath)) { throw "The group mapping '$GroupMapPath' does not exist." }
            $groupRows = @(Import-Csv -LiteralPath $GroupMapPath)
            $hashText = $text + "`n" + [System.IO.File]::ReadAllText($GroupMapPath).Replace("`r`n", "`n")
        }
        $parsed = @{
            SourceOu = $SourceOu; TargetOu = $TargetOu; RemoveSourceGroups = (-not $KeepSourceGroups)
            Groups = @($groupRows | ForEach-Object { [pscustomobject]@{ Source = [string]$_.SourceGroup; Target = [string]$_.TargetGroup } })
            Users = @($rows | ForEach-Object { [pscustomobject]@{ Source = [string]$_.Source; Target = [string]$_.Target; TargetOu = [string]$_.TargetOu; TargetUpn = [string]$_.TargetUpn } })
        }
    }
    else { throw "The migration mapping '$Path' must be a .yaml, .yml or .csv file." }
    $map = [pscustomobject]@{
        SourceOu = [string]$parsed.SourceOu; TargetOu = [string]$parsed.TargetOu; RemoveSourceGroups = [bool]$parsed.RemoveSourceGroups
        Groups = @($parsed.Groups); Users = @($parsed.Users); Sha256 = ''
    }
    Assert-LabMigrationMap -Map $map
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { $map.Sha256 = ([System.BitConverter]::ToString($sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($hashText))) -replace '-', '').ToLowerInvariant() }
    finally { $sha.Dispose() }
    return $map
}

function Get-LabMigrationTargetOu {
    <#
    .SYNOPSIS
        The target OU of one mapped user: the user's own, else the mapping's default.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param([Parameter(Mandatory)]$Map, [Parameter(Mandatory)]$User)
    if ($User.TargetOu) { return [string]$User.TargetOu }
    return [string]$Map.TargetOu
}

function Get-LabMigrationTargetUpn {
    <#
    .SYNOPSIS
        The user principal name an account has after the migration: the mapping's own, else the new account name with the domain suffix the account already had, else the old name unchanged.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param([Parameter(Mandatory)]$User, [Parameter(Mandatory)][AllowEmptyString()][string]$CurrentUpn)
    if ($User.TargetUpn) { return [string]$User.TargetUpn }
    if ([string]$User.Target -eq [string]$User.Source) { return $CurrentUpn }
    $suffix = if ($CurrentUpn -match '@(.+)$') { $Matches[1] } else { '' }
    if (-not $suffix) { return '' }
    return ('{0}@{1}' -f $User.Target, $suffix)
}

function Get-LabMigrationTargetGroup {
    <#
    .SYNOPSIS
        The groups an account should be in after the migration: each group it is in, swapped for its mapped target, and the source groups left out when the mapping removes them.
    #>
    [CmdletBinding()]
    [OutputType([object[]])]
    param([Parameter(Mandatory)]$Map, [Parameter(Mandatory)][AllowEmptyCollection()][string[]]$Groups)
    $out = New-Object System.Collections.Generic.List[string]
    foreach ($group in @($Groups)) {
        $hit = @($Map.Groups | Where-Object { [string]$_.Source -eq $group })
        if ($hit.Count -eq 0) { if ($out -notcontains $group) { $out.Add($group) }; continue }
        if (-not $Map.RemoveSourceGroups -and $out -notcontains $group) { $out.Add($group) }
        if ($out -notcontains [string]$hit[0].Target) { $out.Add([string]$hit[0].Target) }
    }
    return @($out.ToArray() | Sort-Object)
}

function Get-LabMigrationPlan {
    <#
    .SYNOPSIS
        The dry run: reads the directory and lists every planned move and every conflict, changing nothing.
    .DESCRIPTION
        One row per mapped user, with the status Ready (it will move), AlreadyMigrated (the source name is gone and the target account sits in the target OU) or Conflict (it will be skipped). A conflict
        names its kind: SourceMissing, NotInSourceOu, TargetOuMissing, NameClash (another account of the same name already sits in the target OU), SamClash (another account has the target account name),
        UpnClash (another account has the target user principal name), TargetGroupMissing (a mapped target group does not exist) and DuplicateTarget (two rows would produce the same account name or principal name).
        A group the user is in that the mapping does not know is not a conflict: it is listed as a notice and stays as it is.
    .PARAMETER Map
        What Read-LabMigrationMap returned.
    .PARAMETER Directory
        The directory hashtable.
    .OUTPUTS
        An object with Rows and the counts Ready, AlreadyMigrated and Conflict.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param([Parameter(Mandatory)]$Map, [Parameter(Mandatory)][hashtable]$Directory)
    Assert-LabMigrationDirectory -Directory $Directory
    $rows = New-Object System.Collections.Generic.List[object]
    foreach ($u in @($Map.Users)) {
        $conflicts = New-Object System.Collections.Generic.List[string]
        $notices = New-Object System.Collections.Generic.List[string]
        $targetOu = Get-LabMigrationTargetOu -Map $Map -User $u
        $before = & $Directory.GetUser ([string]$u.Source)
        $status = 'Ready'
        $targetUpn = ''
        $adds = @()
        $removes = @()
        if ($null -eq $before) {
            $already = & $Directory.GetUser ([string]$u.Target)
            if ($null -ne $already -and [string]$already.Ou -eq $targetOu) { $status = 'AlreadyMigrated'; $notices.Add("the account $($u.Target) is already in $targetOu") }
            else { $status = 'Conflict'; $conflicts.Add("SourceMissing: no account $($u.Source)") }
        }
        else {
            $targetUpn = Get-LabMigrationTargetUpn -User $u -CurrentUpn ([string]$before.Upn)
            if ([string]$before.Ou -ne [string]$Map.SourceOu -and [string]$before.Ou -ne $targetOu) { $conflicts.Add("NotInSourceOu: $($u.Source) sits in $($before.Ou), not in $($Map.SourceOu)") }
            if (-not (& $Directory.OuExists $targetOu)) { $conflicts.Add("TargetOuMissing: the OU $targetOu does not exist") }
            if ([string]$u.Target -ne [string]$u.Source) {
                $holder = & $Directory.GetUser ([string]$u.Target)
                if ($null -ne $holder) { $conflicts.Add("SamClash: the account name $($u.Target) belongs to another account in $($holder.Ou)") }
            }
            if ($targetUpn -and $targetUpn -ne [string]$before.Upn) {
                $holder = & $Directory.FindUpn $targetUpn
                if ($null -ne $holder -and [string]$holder.Sam -ne [string]$u.Source) { $conflicts.Add("UpnClash: the principal name $targetUpn belongs to $($holder.Sam)") }
            }
            if ([string]$before.Ou -ne $targetOu) {
                $holder = & $Directory.FindName $targetOu ([string]$before.Name)
                if ($null -ne $holder -and [string]$holder.Sam -ne [string]$u.Source) { $conflicts.Add("NameClash: $targetOu already holds an account named '$($before.Name)' ($($holder.Sam))") }
            }
            $adds = @()
            $removes = @()
            foreach ($group in @($before.Groups)) {
                $hit = @($Map.Groups | Where-Object { [string]$_.Source -eq $group })
                if ($hit.Count -eq 0) { $notices.Add("GroupNotMapped: $group is not in the mapping and stays as it is"); continue }
                $targetGroup = [string]$hit[0].Target
                if (-not (& $Directory.GroupExists $targetGroup)) { $conflicts.Add("TargetGroupMissing: the group $targetGroup (for $group) does not exist"); continue }
                if (@($before.Groups) -notcontains $targetGroup -and $adds -notcontains $targetGroup) { $adds += $targetGroup }
                if ($Map.RemoveSourceGroups) { $removes += $group }
            }
            if ($conflicts.Count -gt 0) { $status = 'Conflict' }
            elseif ([string]$u.Target -eq [string]$u.Source -and [string]$before.Ou -eq $targetOu -and ($targetUpn -eq [string]$before.Upn -or -not $targetUpn) -and $adds.Count -eq 0 -and $removes.Count -eq 0) {
                $status = 'AlreadyMigrated'
                $notices.Add("$($u.Source) already sits in $targetOu with nothing to change")
            }
        }
        $rows.Add([pscustomobject]@{
                Source = [string]$u.Source; Target = [string]$u.Target; TargetOu = $targetOu; TargetUpn = $targetUpn; Status = $status
                Conflicts = @($conflicts.ToArray()); Notices = @($notices.ToArray()); GroupAdds = @($adds); GroupRemoves = @($removes); Before = $before
            })
    }
    # Two rows that would produce the same account name or the same principal name: both are conflicts.
    foreach ($row in @($rows.ToArray() | Where-Object { $_.Status -ne 'AlreadyMigrated' })) {
        $same = @($rows.ToArray() | Where-Object { $_ -ne $row -and $_.Status -ne 'AlreadyMigrated' -and ([string]$_.Target -eq [string]$row.Target -or ($row.TargetUpn -and [string]$_.TargetUpn -eq [string]$row.TargetUpn)) })
        if ($same.Count -gt 0) {
            $row.Conflicts = @($row.Conflicts) + @("DuplicateTarget: $($row.Target) would also be produced by $($same[0].Source)")
            $row.Status = 'Conflict'
        }
    }
    $all = @($rows.ToArray())
    $count = { param($s) @($all | Where-Object { $_.Status -eq $s }).Count }
    [pscustomobject]@{ Rows = $all; Ready = (& $count 'Ready'); AlreadyMigrated = (& $count 'AlreadyMigrated'); Conflict = (& $count 'Conflict') }
}

function Save-LabMigrationJournal {
    <#
    .SYNOPSIS
        Writes the journal of what a migration moved to a JSON file, replacing the file in one write.
    #>
    [CmdletBinding(SupportsShouldProcess)]
    param([Parameter(Mandatory)]$Journal, [Parameter(Mandatory)][string]$Path)
    $json = ConvertTo-Json -InputObject $Journal -Depth 8
    if ($PSCmdlet.ShouldProcess($Path, 'write the migration journal')) { [System.IO.File]::WriteAllText($Path, $json, (New-Object System.Text.UTF8Encoding($false))) }
}

function Read-LabMigrationJournal {
    <#
    .SYNOPSIS
        Reads a journal back, or an empty one when the file does not exist yet.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param([Parameter(Mandatory)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return [pscustomobject]@{ Version = 1; MapSha256 = ''; Entries = @() } }
    $journal = [System.IO.File]::ReadAllText($Path) | ConvertFrom-Json
    if ($journal.Version -ne 1) { throw "The migration journal '$Path' has the version '$($journal.Version)'; this code reads version 1." }
    $journal.Entries = @($journal.Entries)
    return $journal
}

function Get-LabMigrationCurrentName {
    <#
    .SYNOPSIS
        The account name a person has right now, from the journal: the target name when the journal says the account was migrated and not undone, else the name it had. Used to say who a migrated
        account's manager is, because the manager may be migrated in the same run, in a later run, or not at all (a conflict).
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param([Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Entry, [Parameter(Mandatory)][AllowEmptyString()][string]$Sam)
    if (-not $Sam) { return '' }
    $hit = @(@($Entry) | Where-Object { [string]$_.Source -eq $Sam -and $_.State -in 'Applied', 'Failed' -and $_.Renamed })
    if ($hit.Count -gt 0) { return [string]$hit[0].Target }
    return $Sam
}

function Get-LabMigrationExpected {
    <#
    .SYNOPSIS
        What a migrated account must read as, apart from its manager: the target OU, account name and principal name, the attributes it had, and the groups swapped through the mapping.
        Worked out from the mapping and the account as it was, never from what the migration says it did. The manager is worked out at read time by Get-LabMigrationCurrentName.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param([Parameter(Mandatory)]$Map, [Parameter(Mandatory)]$Row)
    $b = $Row.Before
    [pscustomobject]@{
        Sam = $Row.Target; Upn = $Row.TargetUpn; Ou = $Row.TargetOu; Enabled = [bool]$b.Enabled; Title = [string]$b.Title; Department = [string]$b.Department
        Description = [string]$b.Description; Groups = @(Get-LabMigrationTargetGroup -Map $Map -Groups @($b.Groups))
    }
}

function Invoke-LabMigrationApply {
    <#
    .SYNOPSIS
        Moves every Ready row of the plan, re-creates its group memberships in the target groups, and writes each step to the journal before going on.
    .DESCRIPTION
        Rows that are Conflict are not touched. A step that throws is recorded on the account's journal entry (State Failed, with the steps that did happen) and the next account goes on, so one bad account
        stops nothing and the undo can still return what was done. After the moves, the manager of each migrated account is read back and re-pointed at the migrated manager only when it reads differently.
        An entry the journal already holds for the same source account is replaced.
    .PARAMETER Plan
        What Get-LabMigrationPlan returned.
    .PARAMETER Map
        What Read-LabMigrationMap returned.
    .PARAMETER Directory
        The directory hashtable.
    .PARAMETER JournalPath
        Where the journal is kept. Written after every step.
    .OUTPUTS
        The journal object.
    #>
    [CmdletBinding(SupportsShouldProcess)]
    [OutputType([pscustomobject])]
    param([Parameter(Mandatory)]$Plan, [Parameter(Mandatory)]$Map, [Parameter(Mandatory)][hashtable]$Directory, [Parameter(Mandatory)][string]$JournalPath)
    Assert-LabMigrationDirectory -Directory $Directory
    $journal = Read-LabMigrationJournal -Path $JournalPath
    $journal.MapSha256 = $Map.Sha256
    $entries = New-Object System.Collections.Generic.List[object]
    foreach ($e in @($journal.Entries)) { $entries.Add($e) }
    $save = {
        $journal.Entries = @($entries.ToArray())
        if ($PSCmdlet.ShouldProcess($JournalPath, 'write the migration journal')) { Save-LabMigrationJournal -Journal $journal -Path $JournalPath }
    }
    $moved = New-Object System.Collections.Generic.List[object]
    foreach ($row in @($Plan.Rows | Where-Object { $_.Status -eq 'Ready' })) {
        $b = $row.Before
        $entry = [pscustomobject]@{
            Source = $row.Source; Target = $row.Target; State = 'InProgress'; At = (Get-Date).ToUniversalTime().ToString('o')
            Before = [pscustomobject]@{ Sam = [string]$b.Sam; Upn = [string]$b.Upn; Ou = [string]$b.Ou; Enabled = [bool]$b.Enabled; Title = [string]$b.Title; Department = [string]$b.Department; Description = [string]$b.Description; ManagerSam = [string]$b.ManagerSam; Groups = @($b.Groups) }
            Expected = (Get-LabMigrationExpected -Map $Map -Row $row)
            Moved = $false; Renamed = $false; GroupsAdded = @(); GroupsRemoved = @(); ManagerRepointed = $false; Error = ''
        }
        $existing = @($entries.ToArray() | Where-Object { $_.Source -eq $row.Source })
        foreach ($old in $existing) { $null = $entries.Remove($old) }
        $entries.Add($entry)
        & $save
        try {
            if ([string]$b.Ou -ne $row.TargetOu) {
                if ($PSCmdlet.ShouldProcess($row.Source, "move to $($row.TargetOu)")) { & $Directory.MoveUser ([string]$row.Source) ([string]$row.TargetOu) }
                $entry.Moved = $true
                & $save
            }
            if ($row.Target -ne $row.Source -or ($row.TargetUpn -and $row.TargetUpn -ne [string]$b.Upn)) {
                if ($PSCmdlet.ShouldProcess($row.Source, "rename to $($row.Target)")) { & $Directory.SetIdentity ([string]$row.Source) ([string]$row.Target) ([string]$row.TargetUpn) }
                $entry.Renamed = $true
                & $save
            }
            foreach ($group in @($row.GroupAdds)) {
                if ($PSCmdlet.ShouldProcess($row.Target, "add to $group")) { & $Directory.AddMember $group ([string]$row.Target) }
                $entry.GroupsAdded = @($entry.GroupsAdded) + @($group)
                & $save
            }
            foreach ($group in @($row.GroupRemoves)) {
                if ($PSCmdlet.ShouldProcess($row.Target, "remove from $group")) { & $Directory.RemoveMember $group ([string]$row.Target) }
                $entry.GroupsRemoved = @($entry.GroupsRemoved) + @($group)
                & $save
            }
            $entry.State = 'Applied'
            $moved.Add($entry)
        }
        catch {
            $entry.State = 'Failed'
            $entry.Error = $_.Exception.Message
        }
        & $save
    }
    foreach ($entry in @($moved.ToArray())) {
        $now = & $Directory.GetUser ([string]$entry.Target)
        $wantManager = Get-LabMigrationCurrentName -Entry @($entries.ToArray()) -Sam ([string]$entry.Before.ManagerSam)
        if ($null -ne $now -and $wantManager -ne '' -and [string]$now.ManagerSam -ne $wantManager) {
            if ($PSCmdlet.ShouldProcess($entry.Target, "point the manager at $wantManager")) { & $Directory.SetManager ([string]$entry.Target) $wantManager }
            $entry.ManagerRepointed = $true
        }
    }
    & $save
    return $journal
}

function Compare-LabMigrationState {
    <#
    .SYNOPSIS
        Reads every journaled account back from the directory and names each difference from what it should read as.
    .DESCRIPTION
        One row per journal entry that is Applied or Failed: Verified, Mismatch (with the list of fields that differ) or Missing (no account with the target name). The directory is read here, after the work,
        and nothing the apply step recorded is believed. An entry that was undone is not compared.
    .OUTPUTS
        One object per entry: Source, Target, Status and Differences.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param([Parameter(Mandatory)]$Journal, [Parameter(Mandatory)][hashtable]$Directory)
    Assert-LabMigrationDirectory -Directory $Directory
    foreach ($entry in @($Journal.Entries | Where-Object { $_.State -in 'Applied', 'Failed' })) {
        $want = $entry.Expected
        $a = & $Directory.GetUser ([string]$entry.Target)
        if ($null -eq $a) {
            [pscustomobject]@{ Source = $entry.Source; Target = $entry.Target; Status = 'Missing'; Differences = @("no account named $($entry.Target)") }
            continue
        }
        $diff = New-Object System.Collections.Generic.List[string]
        if ([string]$a.Ou -ne [string]$want.Ou) { $diff.Add("OU is $($a.Ou), expected $($want.Ou)") }
        if ([string]$a.Upn -ne [string]$want.Upn -and [string]$want.Upn -ne '') { $diff.Add("principal name is $($a.Upn), expected $($want.Upn)") }
        if ([bool]$a.Enabled -ne [bool]$want.Enabled) { $diff.Add("Enabled is $($a.Enabled), expected $($want.Enabled)") }
        if ([string]$a.Title -ne [string]$want.Title) { $diff.Add("Title is '$($a.Title)', expected '$($want.Title)'") }
        if ([string]$a.Department -ne [string]$want.Department) { $diff.Add("Department is '$($a.Department)', expected '$($want.Department)'") }
        if ([string]$a.Description -ne [string]$want.Description) { $diff.Add("Description is '$($a.Description)', expected '$($want.Description)'") }
        $wantManager = Get-LabMigrationCurrentName -Entry @($Journal.Entries) -Sam ([string]$entry.Before.ManagerSam)
        if ([string]$a.ManagerSam -ne $wantManager) { $diff.Add("manager is '$($a.ManagerSam)', expected '$wantManager'") }
        $have = @(@($a.Groups) | Sort-Object)
        $need = @(@($want.Groups) | Sort-Object)
        if (($have -join ';') -ne ($need -join ';')) { $diff.Add("groups are '$($have -join ';')', expected '$($need -join ';')'") }
        $status = if ($diff.Count -eq 0) { 'Verified' } else { 'Mismatch' }
        [pscustomobject]@{ Source = $entry.Source; Target = $entry.Target; Status = $status; Differences = @($diff.ToArray()) }
    }
}

function Get-LabMigrationReport {
    <#
    .SYNOPSIS
        The completion report of a migration: counts that come only from the read-back comparison and the plan's conflicts, never from what the apply step thinks it did.
    .DESCRIPTION
        Verified, Mismatch and Missing come from Compare-LabMigrationState; Conflict is the number of plan rows that were skipped. The outcome is Complete only when nothing is Mismatch, Missing or in Conflict and
        every row the plan calls AlreadyMigrated was also read back from a journal entry (a row nothing read back is Unproven); otherwise Incomplete.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Comparison,
        [Parameter(Mandatory)][AllowEmptyCollection()][object[]]$PlanRow
    )
    $rows = @($Comparison)
    $count = { param($s) @($rows | Where-Object { $_.Status -eq $s }).Count }
    $verified = & $count 'Verified'
    $mismatch = & $count 'Mismatch'
    $missing = & $count 'Missing'
    $conflict = @(@($PlanRow) | Where-Object { $_.Status -eq 'Conflict' }).Count
    $already = @(@($PlanRow) | Where-Object { $_.Status -eq 'AlreadyMigrated' }).Count
    $readTargets = @($rows | ForEach-Object { [string]$_.Target })
    # A row that reads AlreadyMigrated but that no journal entry ever read back is not proven by anything: it keeps the run Incomplete.
    $unproven = @(@($PlanRow) | Where-Object { $_.Status -eq 'AlreadyMigrated' -and $readTargets -notcontains [string]$_.Target }).Count
    $outcome = if ($mismatch -eq 0 -and $missing -eq 0 -and $conflict -eq 0 -and $unproven -eq 0) { 'Complete' } else { 'Incomplete' }
    [pscustomobject]@{ Outcome = $outcome; Verified = $verified; Mismatch = $mismatch; Missing = $missing; Conflict = $conflict; AlreadyMigrated = $already; Unproven = $unproven; Rows = $rows }
}

function Invoke-LabMigrationUndo {
    <#
    .SYNOPSIS
        Returns exactly what the journal says the migration moved, newest first, and reads each account back to count it as restored.
    .DESCRIPTION
        For each journal entry that is Applied or Failed: when the account still sits where the migration left it (it was moved and the target name is still there), the steps the journal records are reversed
        (the memberships the migration removed are put back, the ones it added are taken out, the name and principal name go back, the account moves back to its old OU, a manager the migration re-pointed is
        put back). An account someone moved or renamed since is Skipped and left alone. Accounts the journal does not name are never touched. The entry then reads Restored only when a fresh read of the directory
        shows the old OU, name and principal name, every old group and none of the groups the migration added; otherwise Unverified.
    .OUTPUTS
        An object with Restored, Skipped, Unverified, Rows and the journal.
    #>
    [CmdletBinding(SupportsShouldProcess)]
    [OutputType([pscustomobject])]
    param([Parameter(Mandatory)][hashtable]$Directory, [Parameter(Mandatory)][string]$JournalPath)
    Assert-LabMigrationDirectory -Directory $Directory
    $journal = Read-LabMigrationJournal -Path $JournalPath
    $rows = New-Object System.Collections.Generic.List[object]
    $entries = @($journal.Entries)
    for ($i = $entries.Count - 1; $i -ge 0; $i--) {
        $entry = $entries[$i]
        if ($entry.State -notin 'Applied', 'Failed') { continue }
        $b = $entry.Before
        $name = if ($entry.Renamed) { [string]$entry.Target } else { [string]$entry.Source }
        $now = & $Directory.GetUser $name
        $expectedOu = if ($entry.Moved) { [string]$entry.Expected.Ou } else { [string]$b.Ou }
        if ($null -eq $now) { $rows.Add([pscustomobject]@{ Source = $entry.Source; Status = 'Skipped'; Detail = "no account named $name any more" }); continue }
        if ([string]$now.Ou -ne $expectedOu) { $rows.Add([pscustomobject]@{ Source = $entry.Source; Status = 'Skipped'; Detail = "$name sits in $($now.Ou) now, not in $expectedOu where the migration left it" }); continue }
        if ($PSCmdlet.ShouldProcess($name, 'undo the migration of this account')) {
            foreach ($group in @($entry.GroupsRemoved)) { if (& $Directory.GroupExists $group) { & $Directory.AddMember $group $name } }
            foreach ($group in @($entry.GroupsAdded)) { if (@($b.Groups) -notcontains $group) { & $Directory.RemoveMember $group $name } }
            if ($entry.Renamed) { & $Directory.SetIdentity $name ([string]$b.Sam) ([string]$b.Upn); $name = [string]$b.Sam }
            if ($entry.Moved) { & $Directory.MoveUser $name ([string]$b.Ou) }
            if ($entry.ManagerRepointed) { & $Directory.SetManager $name (Get-LabMigrationCurrentName -Entry $entries -Sam ([string]$b.ManagerSam)) }
        }
        $back = & $Directory.GetUser ([string]$b.Sam)
        $problems = New-Object System.Collections.Generic.List[string]
        if ($null -eq $back) { $problems.Add("no account named $($b.Sam) after the undo") }
        else {
            if ([string]$back.Ou -ne [string]$b.Ou) { $problems.Add("OU is $($back.Ou), expected $($b.Ou)") }
            if ([string]$back.Upn -ne [string]$b.Upn) { $problems.Add("principal name is $($back.Upn), expected $($b.Upn)") }
            foreach ($group in @($b.Groups)) { if (@($back.Groups) -notcontains $group) { $problems.Add("not back in $group") } }
            foreach ($group in @($entry.GroupsAdded)) { if (@($b.Groups) -notcontains $group -and @($back.Groups) -contains $group) { $problems.Add("still in $group") } }
        }
        if ($problems.Count -eq 0) { $entry.State = 'Undone'; $rows.Add([pscustomobject]@{ Source = $entry.Source; Status = 'Restored'; Detail = "back in $($b.Ou) as $($b.Sam)" }) }
        else { $rows.Add([pscustomobject]@{ Source = $entry.Source; Status = 'Unverified'; Detail = ($problems -join '; ') }) }
    }
    $journal.Entries = $entries
    if ($PSCmdlet.ShouldProcess($JournalPath, 'write the migration journal')) { Save-LabMigrationJournal -Journal $journal -Path $JournalPath }
    $all = @($rows.ToArray())
    $count = { param($s) @($all | Where-Object { $_.Status -eq $s }).Count }
    [pscustomobject]@{ Restored = (& $count 'Restored'); Skipped = (& $count 'Skipped'); Unverified = (& $count 'Unverified'); Rows = $all; Journal = $journal }
}

function Read-LabMigrationSeed {
    <#
    .SYNOPSIS
        Reads the file that says what the lab seeds before a migration (the OUs, the groups, the legacy and the planted accounts) and refuses one that contradicts itself.
    .DESCRIPTION
        Checks: the version; the tag; every OU's parent is declared before it; every group and user sits in a declared OU; every user group is declared; every manager is a declared user; an account name
        appears once; two accounts of one OU do not share a display name. Returns the OUs as paths, the groups, and the users with the display name and the user principal name worked out.
    .PARAMETER Path
        The seed JSON.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param([Parameter(Mandatory)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { throw "The migration seed '$Path' does not exist." }
    $seed = [System.IO.File]::ReadAllText($Path) | ConvertFrom-Json
    $problems = New-Object System.Collections.Generic.List[string]
    if ($seed.version -ne 1) { $problems.Add("version must be 1, not '$($seed.version)'.") }
    if ([string]$seed.tag -notmatch '^[a-z][a-z0-9-]{3,30}$') { $problems.Add("tag '$($seed.tag)' must be 4 to 31 lower case letters, digits or hyphens.") }
    if ([string]$seed.upnSuffix -notmatch '^[a-z0-9-]+(\.[a-z0-9-]+)+$') { $problems.Add("upnSuffix '$($seed.upnSuffix)' is not a domain name.") }
    $ouPaths = @{}
    $ous = New-Object System.Collections.Generic.List[string]
    foreach ($ou in @($seed.ous)) {
        $full = if ($ou.path) { "$($ou.path)/$($ou.name)" } else { [string]$ou.name }
        if ($ou.path -and -not $ouPaths.ContainsKey([string]$ou.path)) { $problems.Add("The OU '$full' is listed before its parent '$($ou.path)'.") }
        if ($ouPaths.ContainsKey($full)) { $problems.Add("The OU '$full' is listed twice.") }
        $ouPaths[$full] = $true
        $ous.Add($full)
    }
    $groupNames = @{}
    foreach ($g in @($seed.groups)) {
        if (-not $ouPaths.ContainsKey([string]$g.ou)) { $problems.Add("Group '$($g.name)' sits in '$($g.ou)', which is not in the OU list.") }
        if ($g.scope -notin 'Global', 'DomainLocal', 'Universal') { $problems.Add("Group '$($g.name)' has the scope '$($g.scope)'.") }
        if ($groupNames.ContainsKey([string]$g.name)) { $problems.Add("Group '$($g.name)' is listed twice.") }
        $groupNames[[string]$g.name] = $true
    }
    $sams = @{}
    foreach ($u in @($seed.users)) { $sams[[string]$u.sam] = $true }
    $seenSam = @{}
    $seenName = @{}
    $users = New-Object System.Collections.Generic.List[object]
    foreach ($u in @($seed.users)) {
        if ([string]$u.sam -cnotmatch '^[a-z][a-z0-9._-]{1,19}$') { $problems.Add("'$($u.sam)' is not a valid account name.") }
        if ($seenSam.ContainsKey([string]$u.sam)) { $problems.Add("The account '$($u.sam)' is listed twice.") }
        $seenSam[[string]$u.sam] = $true
        if (-not $ouPaths.ContainsKey([string]$u.ou)) { $problems.Add("'$($u.sam)' sits in '$($u.ou)', which is not in the OU list.") }
        foreach ($g in @($u.groups)) { if (-not $groupNames.ContainsKey([string]$g)) { $problems.Add("'$($u.sam)' is in the group '$g', which is not declared.") } }
        if ($u.managerSam -and -not $sams.ContainsKey([string]$u.managerSam)) { $problems.Add("'$($u.sam)' has the manager '$($u.managerSam)', who is not declared.") }
        $display = '{0} {1}' -f $u.givenName, $u.surname
        $key = "$($u.ou)|$($display.ToLowerInvariant())"
        if ($seenName.ContainsKey($key)) { $problems.Add("'$($u.sam)' and '$($seenName[$key])' share the display name '$display' in $($u.ou).") }
        $seenName[$key] = [string]$u.sam
        $users.Add([pscustomobject]@{
                Sam = [string]$u.sam; GivenName = [string]$u.givenName; Surname = [string]$u.surname; Name = $display; Upn = ('{0}@{1}' -f $u.sam, $seed.upnSuffix)
                Title = [string]$u.title; Department = [string]$u.department; Ou = [string]$u.ou; Enabled = [bool]$u.enabled; Groups = @($u.groups | Where-Object { $_ })
                ManagerSam = [string]$u.managerSam; Role = [string]$u.role
            })
    }
    if ($problems.Count -gt 0) { throw ("The migration seed is refused:`n  " + ($problems -join "`n  ")) }
    [pscustomobject]@{ Tag = [string]$seed.tag; UpnSuffix = [string]$seed.upnSuffix; Ous = @($ous.ToArray()); Groups = @($seed.groups); Users = @($users.ToArray()) }
}
