# The pure part of the Windows lab: reading and checking lab.json, reading the seed users CSV, hashing it, and comparing what Active Directory holds with what the CSV says it should hold.
# Nothing here touches Windows. It is dot-sourced by the guest scripts (Windows PowerShell 5.1 on the server) and by the Pester tests that run on Linux in CI, so it sticks to syntax both accept
# (no ternary, no null coalescing, no pipeline chains).

function ConvertTo-LabIpNumber {
    <#
    .SYNOPSIS
        An IPv4 address as one unsigned number, so ranges and subnets can be compared with plain arithmetic. Throws on anything that is not four octets of 0 to 255.
    #>
    [CmdletBinding()]
    [OutputType([uint32])]
    param([Parameter(Mandatory)][AllowEmptyString()][string]$Address)
    $parts = $Address.Split('.')
    if ($parts.Count -ne 4) { throw "'$Address' is not an IPv4 address." }
    [uint32]$number = 0
    foreach ($part in $parts) {
        if ($part -notmatch '^\d{1,3}$' -or [int]$part -gt 255) { throw "'$Address' is not an IPv4 address." }
        $number = [uint32](([uint64]$number * 256) + [uint64][int]$part)
    }
    return $number
}

function Test-LabIpInSubnet {
    <#
    .SYNOPSIS
        True when Address lies inside the subnet that Network and PrefixLength describe.
    #>
    [CmdletBinding()]
    [OutputType([bool])]
    param(
        [Parameter(Mandatory)][string]$Address,
        [Parameter(Mandatory)][string]$Network,
        [Parameter(Mandatory)][ValidateRange(0, 32)][int]$PrefixLength
    )
    $size = [math]::Pow(2, 32 - $PrefixLength)
    $base = [uint64](ConvertTo-LabIpNumber -Address $Network)
    $base = $base - ($base % $size)
    $value = [uint64](ConvertTo-LabIpNumber -Address $Address)
    return ($value -ge $base -and $value -lt ($base + $size))
}

function Get-LabReverseZoneName {
    <#
    .SYNOPSIS
        The in-addr.arpa zone name for a /8, /16 or /24 network written as "10.0.2.0/24".
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param([Parameter(Mandatory)][string]$Network)
    if ($Network -notmatch '^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})/(8|16|24)$') { throw "The reverse zone network '$Network' must be a /8, /16 or /24 such as 10.0.2.0/24." }
    $octets = @($Matches[1], $Matches[2], $Matches[3], $Matches[4])
    $keep = [int]$Matches[5] / 8
    $used = @($octets[0..($keep - 1)])
    [array]::Reverse($used)
    return (($used -join '.') + '.in-addr.arpa')
}

function Read-LabConfig {
    <#
    .SYNOPSIS
        Reads lab.json and refuses it when it contradicts itself. Returns the parsed object.
    .DESCRIPTION
        Checks, each with its own message: the computer name is a valid NetBIOS name; the forest name is a .test name and the NetBIOS domain name is short enough; the guest address, gateway and
        forwarder are valid and the gateway is in the guest's subnet; every DNS record is well formed and an A record never repeats a name; every PTR address is inside its reverse zone; the DHCP
        range, exclusions and reservations are inside the scope's subnet and each exclusion and reservation is inside the range (a reservation outside the range is allowed only when it is not inside
        an exclusion); every OU's parent is declared before it; every GPO link names an OU of the tree, 'DOMAIN' or 'Domain Controllers'; every group and seed user sits in a declared OU.
    .PARAMETER Path
        The lab.json to read.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param([Parameter(Mandatory)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { throw "The lab configuration '$Path' does not exist." }
    $config = Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
    $problems = New-Object System.Collections.Generic.List[string]

    if ($config.computerName -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{0,14}$' -or $config.computerName -match '^\d+$') { $problems.Add("computerName '$($config.computerName)' is not a valid NetBIOS computer name (1 to 15 letters, digits and hyphens, not all digits).") }
    if ($config.forest.name -cnotmatch '^[a-z0-9-]+(\.[a-z0-9-]+)*\.test$') { $problems.Add("forest.name '$($config.forest.name)' must be a lower case name ending in .test.") }
    if ($config.forest.netbios -cnotmatch '^[A-Z0-9-]{1,15}$') { $problems.Add("forest.netbios '$($config.forest.netbios)' must be 1 to 15 upper case letters, digits or hyphens.") }
    if ($config.computerName -eq $config.forest.netbios) { $problems.Add('computerName and forest.netbios must differ.') }

    $net = $config.network
    foreach ($field in 'address', 'gateway', 'forwarder') {
        try { $null = ConvertTo-LabIpNumber -Address ([string]$net.$field) } catch { $problems.Add("network.$field is not an IPv4 address.") }
    }
    if ($problems.Count -eq 0 -and -not (Test-LabIpInSubnet -Address $net.gateway -Network $net.address -PrefixLength ([int]$net.prefixLength))) { $problems.Add('network.gateway is not in the guest subnet.') }

    $zoneSuffix = '.' + $config.forest.name + '.'
    $seenA = @{}
    foreach ($r in @($config.dns.records)) {
        if ($r.name -cnotmatch '^[a-z0-9]([a-z0-9-]*[a-z0-9])?$') { $problems.Add("DNS record name '$($r.name)' is not a plain host label.") }
        if ($r.type -eq 'A') {
            try { $null = ConvertTo-LabIpNumber -Address ([string]$r.address) } catch { $problems.Add("DNS A record '$($r.name)' has an address that is not IPv4.") }
            if ($seenA.ContainsKey($r.name)) { $problems.Add("DNS A record '$($r.name)' is listed twice.") }
            $seenA[$r.name] = $true
        }
        elseif ($r.type -eq 'CNAME') {
            if (-not ([string]$r.target).EndsWith('.')) { $problems.Add("DNS CNAME '$($r.name)' target must be a fully qualified name ending in a dot.") }
            elseif (-not ([string]$r.target).EndsWith($zoneSuffix)) { $problems.Add("DNS CNAME '$($r.name)' target is outside the zone $($config.forest.name).") }
        }
        else { $problems.Add("DNS record '$($r.name)' has the type '$($r.type)'; only A and CNAME are supported.") }
    }
    foreach ($r in @($config.dns.records | Where-Object { $_.type -eq 'CNAME' })) {
        $targetHost = ([string]$r.target).Split('.')[0]
        if (-not $seenA.ContainsKey($targetHost)) { $problems.Add("DNS CNAME '$($r.name)' points at '$targetHost', which has no A record here.") }
    }
    foreach ($zone in @($config.dns.reverseZones)) {
        try {
            $null = Get-LabReverseZoneName -Network $zone.network
            $base = ($zone.network -split '/')[0]
            $prefix = [int](($zone.network -split '/')[1])
            foreach ($p in @($zone.ptr)) {
                if (-not (Test-LabIpInSubnet -Address $p.address -Network $base -PrefixLength $prefix)) { $problems.Add("PTR address $($p.address) is outside the reverse zone $($zone.network).") }
                if (-not ([string]$p.name).EndsWith('.')) { $problems.Add("PTR name '$($p.name)' must end in a dot.") }
            }
        }
        catch { $problems.Add($_.Exception.Message) }
    }

    $scope = $config.dhcp.scope
    try {
        foreach ($field in 'network', 'startRange', 'endRange', 'router', 'dnsServer') { $null = ConvertTo-LabIpNumber -Address ([string]$scope.$field) }
        $inScope = { param($a) Test-LabIpInSubnet -Address $a -Network $scope.network -PrefixLength ([int]$scope.prefixLength) }
        $start = ConvertTo-LabIpNumber -Address $scope.startRange
        $end = ConvertTo-LabIpNumber -Address $scope.endRange
        if (-not (& $inScope $scope.startRange) -or -not (& $inScope $scope.endRange)) { $problems.Add('The DHCP range is outside the scope network.') }
        if ($start -ge $end) { $problems.Add('The DHCP range starts at or after its end.') }
        if (-not (& $inScope $scope.router)) { $problems.Add('The DHCP router option is outside the scope network.') }
        if ([int]$scope.leaseHours -lt 1) { $problems.Add('dhcp.scope.leaseHours must be at least 1.') }
        $excluded = @()
        foreach ($x in @($config.dhcp.exclusions)) {
            $xs = ConvertTo-LabIpNumber -Address $x.start
            $xe = ConvertTo-LabIpNumber -Address $x.end
            if ($xs -gt $xe) { $problems.Add("The exclusion $($x.start) to $($x.end) ends before it starts.") }
            if ($xs -lt $start -or $xe -gt $end) { $problems.Add("The exclusion $($x.start) to $($x.end) is not inside the DHCP range.") }
            $excluded += , @($xs, $xe)
        }
        foreach ($res in @($config.dhcp.reservations)) {
            $n = ConvertTo-LabIpNumber -Address $res.ipAddress
            if (-not (& $inScope $res.ipAddress)) { $problems.Add("The reservation $($res.name) ($($res.ipAddress)) is outside the scope network.") }
            foreach ($pair in $excluded) { if ($n -ge $pair[0] -and $n -le $pair[1]) { $problems.Add("The reservation $($res.name) ($($res.ipAddress)) is inside an exclusion.") } }
            if ($res.clientId -notmatch '^([0-9A-Fa-f]{2}-){5}[0-9A-Fa-f]{2}$') { $problems.Add("The reservation $($res.name) has a client id that is not a MAC address written with hyphens.") }
        }
    }
    catch { $problems.Add("dhcp: $($_.Exception.Message)") }

    $ouPaths = @{}
    foreach ($ou in @($config.ous)) {
        $full = if ($ou.path) { "$($ou.path)/$($ou.name)" } else { [string]$ou.name }
        if ($ou.path -and -not $ouPaths.ContainsKey([string]$ou.path)) { $problems.Add("The OU '$full' is listed before its parent '$($ou.path)'.") }
        if ($ouPaths.ContainsKey($full)) { $problems.Add("The OU '$full' is listed twice.") }
        $ouPaths[$full] = $true
    }
    foreach ($gpo in @($config.gpos)) {
        if (-not $gpo.name) { $problems.Add('A GPO has no name.') }
        foreach ($link in @($gpo.links)) {
            if ($link -ne 'DOMAIN' -and $link -ne 'Domain Controllers' -and -not $ouPaths.ContainsKey([string]$link)) { $problems.Add("GPO '$($gpo.name)' is linked to '$link', which is not in the OU tree.") }
        }
        if (@($gpo.registry).Count -eq 0) { $problems.Add("GPO '$($gpo.name)' sets nothing.") }
        foreach ($setting in @($gpo.registry)) {
            if ($setting.type -notin 'String', 'DWord', 'ExpandString', 'MultiString', 'QWord') { $problems.Add("GPO '$($gpo.name)' value '$($setting.value)' has the unsupported type '$($setting.type)'.") }
            if ($setting.key -notmatch '^HK(LM|CU)\\') { $problems.Add("GPO '$($gpo.name)' key '$($setting.key)' must start with HKLM\ or HKCU\.") }
        }
    }
    foreach ($g in @($config.groups)) {
        if (-not $ouPaths.ContainsKey([string]$g.ou)) { $problems.Add("Group '$($g.name)' sits in '$($g.ou)', which is not in the OU tree.") }
        if ($g.scope -notin 'Global', 'DomainLocal', 'Universal') { $problems.Add("Group '$($g.name)' has the scope '$($g.scope)'.") }
    }
    $pol = $config.passwordPolicy
    if ([int]$pol.minPasswordLength -lt 8 -or [int]$pol.minPasswordLength -gt 128) { $problems.Add('passwordPolicy.minPasswordLength must be 8 to 128.') }
    if ([int]$pol.lockoutObservationMinutes -gt [int]$pol.lockoutDurationMinutes) { $problems.Add('The lockout observation window cannot be longer than the lockout duration.') }

    if ($problems.Count -gt 0) { throw ("lab.json is refused:`n  " + ($problems -join "`n  ")) }
    return $config
}

function Get-LabFileHash {
    <#
    .SYNOPSIS
        The SHA-256 of a text file with its line endings read as LF, so the hash is the same on Windows and Linux whatever git did to the endings.
    #>
    [CmdletBinding()]
    [OutputType([string])]
    param([Parameter(Mandatory)][string]$Path)
    $text = [System.IO.File]::ReadAllText($Path).Replace("`r`n", "`n")
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($text)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { return ([System.BitConverter]::ToString($sha.ComputeHash($bytes)) -replace '-', '').ToLowerInvariant() }
    finally { $sha.Dispose() }
}

function Read-LabUserCsv {
    <#
    .SYNOPSIS
        Reads the seed users CSV and refuses a file with a bad or repeated account name, a missing name, or an OU the tree does not have.
    .PARAMETER Path
        The CSV: SamAccountName, GivenName, Surname, Title, Department, Ou, Groups (names separated by semicolons, may be empty).
    .PARAMETER Config
        The object Read-LabConfig returned; its OU tree and groups decide what is allowed.
    .OUTPUTS
        One object per user with the Groups already split into an array and the OU as a path such as LabCorp/Users.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][pscustomobject]$Config
    )
    $rows = @(Import-Csv -LiteralPath $Path)
    $ouPaths = @{}
    foreach ($ou in @($Config.ous)) { $ouPaths[$(if ($ou.path) { "$($ou.path)/$($ou.name)" } else { [string]$ou.name })] = $true }
    $groupNames = @{}
    foreach ($g in @($Config.groups)) { $groupNames[[string]$g.name] = $true }
    $seen = @{}
    $problems = New-Object System.Collections.Generic.List[string]
    $line = 1
    foreach ($row in $rows) {
        $line++
        $sam = [string]$row.SamAccountName
        if ($sam -cnotmatch '^[a-z][a-z0-9._-]{1,19}$') { $problems.Add("line ${line}: '$sam' is not a valid account name (2 to 20 lower case letters, digits, dot, underscore or hyphen, starting with a letter).") }
        if ($seen.ContainsKey($sam)) { $problems.Add("line ${line}: '$sam' appears twice.") }
        $seen[$sam] = $true
        if (-not $row.GivenName -or -not $row.Surname) { $problems.Add("line ${line}: '$sam' needs a given name and a surname.") }
        if (-not $ouPaths.ContainsKey([string]$row.Ou)) { $problems.Add("line ${line}: '$sam' names the OU '$($row.Ou)', which is not in the OU tree.") }
        foreach ($g in @(([string]$row.Groups).Split(';') | Where-Object { $_ })) {
            if (-not $groupNames.ContainsKey($g)) { $problems.Add("line ${line}: '$sam' names the group '$g', which lab.json does not declare.") }
        }
    }
    if ($problems.Count -gt 0) { throw ("The users file is refused:`n  " + ($problems -join "`n  ")) }
    foreach ($row in $rows) {
        [pscustomobject]@{
            SamAccountName = [string]$row.SamAccountName
            GivenName      = [string]$row.GivenName
            Surname        = [string]$row.Surname
            DisplayName    = ('{0} {1}' -f $row.GivenName, $row.Surname)
            Title          = [string]$row.Title
            Department     = [string]$row.Department
            Ou             = [string]$row.Ou
            Groups         = @(([string]$row.Groups).Split(';') | Where-Object { $_ })
        }
    }
}

function Compare-LabUserState {
    <#
    .SYNOPSIS
        Compares the users the seed says should exist with the users read back from Active Directory and names every difference.
    .DESCRIPTION
        Expected is the output of Read-LabUserCsv. Actual is what was read from AD: one object per account with SamAccountName, Ou (as a LabCorp/Users path), Enabled, Title, Department, Groups (names)
        and Tag (the description marker the seeding wrote). Each expected user comes out as Verified, Missing or Mismatch with the list of fields that differ. An account in AD that carries the seed's
        tag but is not in the CSV is Extra, and is the only kind of extra account reported: accounts the seed never made are not its business.
    .OUTPUTS
        One object per user: SamAccountName, Status (Verified, Missing, Mismatch, Extra) and Differences (an array of text).
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param(
        [Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Expected,
        [Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Actual,
        [Parameter(Mandatory)][string]$Tag
    )
    $byName = @{}
    foreach ($a in @($Actual)) { $byName[[string]$a.SamAccountName] = $a }
    $wanted = @{}
    foreach ($e in @($Expected)) {
        $wanted[[string]$e.SamAccountName] = $true
        $a = $byName[[string]$e.SamAccountName]
        if ($null -eq $a) {
            [pscustomobject]@{ SamAccountName = $e.SamAccountName; Status = 'Missing'; Differences = @('the account does not exist') }
            continue
        }
        $diff = New-Object System.Collections.Generic.List[string]
        if ([string]$a.Ou -ne [string]$e.Ou) { $diff.Add("OU is $($a.Ou), expected $($e.Ou)") }
        $shouldBeEnabled = ($e.Ou -notlike '*/Disabled')
        if ([bool]$a.Enabled -ne $shouldBeEnabled) { $diff.Add("Enabled is $($a.Enabled), expected $shouldBeEnabled") }
        if ([string]$a.Title -ne [string]$e.Title) { $diff.Add("Title is '$($a.Title)', expected '$($e.Title)'") }
        if ([string]$a.Department -ne [string]$e.Department) { $diff.Add("Department is '$($a.Department)', expected '$($e.Department)'") }
        $have = @(@($a.Groups) | Sort-Object)
        $want = @(@($e.Groups) | Sort-Object)
        if (($have -join ';') -ne ($want -join ';')) { $diff.Add("groups are '$($have -join ';')', expected '$($want -join ';')'") }
        $status = if ($diff.Count -eq 0) { 'Verified' } else { 'Mismatch' }
        [pscustomobject]@{ SamAccountName = $e.SamAccountName; Status = $status; Differences = @($diff) }
    }
    foreach ($a in @($Actual)) {
        if (-not $wanted.ContainsKey([string]$a.SamAccountName) -and [string]$a.Tag -eq $Tag) {
            [pscustomobject]@{ SamAccountName = $a.SamAccountName; Status = 'Extra'; Differences = @('the account carries the seed tag but is not in the CSV') }
        }
    }
}

function Get-LabUserReport {
    <#
    .SYNOPSIS
        The completion report of a users run: counts that come only from the comparison of a fresh read of AD with the CSV, never from what the script thinks it did.
    #>
    [CmdletBinding()]
    [OutputType([pscustomobject])]
    param([Parameter(Mandatory)][AllowEmptyCollection()][object[]]$Comparison)
    $rows = @($Comparison)
    $count = { param($s) @($rows | Where-Object { $_.Status -eq $s }).Count }
    $verified = & $count 'Verified'
    $missing = & $count 'Missing'
    $mismatch = & $count 'Mismatch'
    $extra = & $count 'Extra'
    $outcome = if ($missing -eq 0 -and $mismatch -eq 0 -and $extra -eq 0) { 'Complete' } else { 'Incomplete' }
    [pscustomobject]@{ Outcome = $outcome; Verified = $verified; Missing = $missing; Mismatch = $mismatch; Extra = $extra; Rows = $rows }
}
