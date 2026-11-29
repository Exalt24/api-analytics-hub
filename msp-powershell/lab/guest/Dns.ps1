# Runs INSIDE the guest. Creates the DNS records in lab.json (A, CNAME, and a reverse lookup zone with PTR records), a forwarder for names outside the lab, then reads every record back
# with Resolve-DnsName against this server and reports Verified, Mismatch or Missing for each. Idempotent: a record that already says the right thing is left alone.
[CmdletBinding()]
[OutputType([pscustomobject])]
param([Parameter(Mandatory)][string]$ConfigPath)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'LabConfig.Lib.ps1')
$config = Read-LabConfig -Path $ConfigPath
Import-Module DnsServer
$zone = $config.forest.name
$created = 0; $updated = 0; $unchanged = 0
$actions = New-Object System.Collections.Generic.List[string]

$forwarders = @((Get-DnsServerForwarder).IPAddress | ForEach-Object { $_.IPAddressToString })
if ($forwarders -notcontains $config.network.forwarder) {
    Add-DnsServerForwarder -IPAddress $config.network.forwarder
    $actions.Add("forwarder $($config.network.forwarder)")
}
$null = Get-DnsServerZone -Name $zone

foreach ($r in $config.dns.records) {
    $existing = @(Get-DnsServerResourceRecord -ZoneName $zone -Name $r.name -RRType $r.type -ErrorAction SilentlyContinue)
    $value = if ($r.type -eq 'A') { $r.address } else { $r.target }
    $same = $false
    if ($existing.Count -eq 1) {
        $have = if ($r.type -eq 'A') { $existing[0].RecordData.IPv4Address.IPAddressToString } else { $existing[0].RecordData.HostNameAlias }
        $same = ($have -eq $value)
    }
    if ($same) { $unchanged++; continue }
    foreach ($old in $existing) { Remove-DnsServerResourceRecord -ZoneName $zone -InputObject $old -Force }
    if ($r.type -eq 'A') { Add-DnsServerResourceRecordA -ZoneName $zone -Name $r.name -IPv4Address $r.address }
    else { Add-DnsServerResourceRecordCName -ZoneName $zone -Name $r.name -HostNameAlias $r.target }
    if ($existing.Count -gt 0) { $updated++ } else { $created++ }
    $actions.Add("$($r.type) $($r.name) -> $value")
}

foreach ($rz in $config.dns.reverseZones) {
    $reverseName = Get-LabReverseZoneName -Network $rz.network
    if (-not (Get-DnsServerZone -Name $reverseName -ErrorAction SilentlyContinue)) {
        Add-DnsServerPrimaryZone -NetworkId $rz.network -ReplicationScope Domain -DynamicUpdate Secure
        $actions.Add("reverse zone $reverseName")
        $created++
    }
    foreach ($p in $rz.ptr) {
        $label = $p.address.Split('.')[3]
        $existing = @(Get-DnsServerResourceRecord -ZoneName $reverseName -Name $label -RRType PTR -ErrorAction SilentlyContinue)
        if ($existing.Count -eq 1 -and $existing[0].RecordData.PtrDomainName -eq $p.name) { $unchanged++; continue }
        foreach ($old in $existing) { Remove-DnsServerResourceRecord -ZoneName $reverseName -InputObject $old -Force }
        Add-DnsServerResourceRecordPtr -ZoneName $reverseName -Name $label -PtrDomainName $p.name
        if ($existing.Count -gt 0) { $updated++ } else { $created++ }
        $actions.Add("PTR $($p.address) -> $($p.name)")
    }
}

# Read every record back through the DNS server's own answers, not through the cmdlets that wrote it.
$checks = New-Object System.Collections.Generic.List[object]
foreach ($r in $config.dns.records) {
    $fqdn = "$($r.name).$zone"
    $answer = @(Resolve-DnsName -Name $fqdn -Type $r.type -Server 127.0.0.1 -DnsOnly -ErrorAction SilentlyContinue | Where-Object { $_.Type -eq $r.type -and $_.Name -eq $fqdn })
    $wanted = if ($r.type -eq 'A') { $r.address } else { $r.target.TrimEnd('.') }
    $got = if ($answer.Count -eq 0) { '' } elseif ($r.type -eq 'A') { $answer[0].IPAddress } else { $answer[0].NameHost.TrimEnd('.') }
    $status = if ($answer.Count -eq 0) { 'Missing' } elseif ($got -eq $wanted) { 'Verified' } else { 'Mismatch' }
    $checks.Add([pscustomobject]@{ Name = $fqdn; Type = $r.type; Expected = $wanted; Got = $got; Status = $status })
}
foreach ($rz in $config.dns.reverseZones) {
    foreach ($p in $rz.ptr) {
        $arpa = (($p.address.Split('.') | ForEach-Object { $_ })[3..0] -join '.') + '.in-addr.arpa'
        $answer = @(Resolve-DnsName -Name $p.address -Type PTR -Server 127.0.0.1 -DnsOnly -ErrorAction SilentlyContinue | Where-Object { $_.Type -eq 'PTR' })
        $got = if ($answer.Count -eq 0) { '' } else { $answer[0].NameHost.TrimEnd('.') }
        $wanted = $p.name.TrimEnd('.')
        $status = if ($answer.Count -eq 0) { 'Missing' } elseif ($got -eq $wanted) { 'Verified' } else { 'Mismatch' }
        $checks.Add([pscustomobject]@{ Name = $arpa; Type = 'PTR'; Expected = $wanted; Got = $got; Status = $status })
    }
}
$bad = @($checks | Where-Object { $_.Status -ne 'Verified' })
$verifiedCount = @($checks | Where-Object { $_.Status -eq 'Verified' }).Count
$notVerified = ''
if ($bad.Count -gt 0) { $notVerified = ', NOT verified: ' + (@($bad | ForEach-Object { $_.Name }) -join ', ') }
$recordNames = @($config.dns.records | ForEach-Object { $_.name })
$dump = @()
foreach ($row in @(Get-DnsServerResourceRecord -ZoneName $zone)) {
    if ($recordNames -notcontains $row.HostName) { continue }
    $value = if ($row.RecordType -eq 'A') { $row.RecordData.IPv4Address.IPAddressToString } else { $row.RecordData.HostNameAlias }
    $dump += ('{0,-10} {1,-6} {2}' -f $row.HostName, $row.RecordType, $value)
}
$changed = (($created + $updated) -gt 0)
$summary = "created $created, updated $updated, unchanged $unchanged; read back $verifiedCount of $($checks.Count) records as Verified$notVerified"
[pscustomobject]@{
    Phase = 'Dns'; Changed = $changed; Summary = $summary
    Actions = $actions.ToArray(); Checks = $checks.ToArray(); ZoneDump = $dump
}
