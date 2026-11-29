# Runs INSIDE the guest after the promotion restart. Waits until Active Directory answers and the domain controller services are up, then reads the domain back:
# forest and domain mode, global catalog, the SYSVOL and NETLOGON shares, and the tests dcdiag ran with their results.
[CmdletBinding()]
[OutputType([pscustomobject])]
param([ValidateRange(1, 120)][int]$TimeoutMinutes = 20)
$ErrorActionPreference = 'Stop'
$deadline = (Get-Date).AddMinutes($TimeoutMinutes)
$last = ''
$domain = $null
while ((Get-Date) -lt $deadline) {
    try {
        $services = Get-Service -Name NTDS, DNS, Netlogon, KDC, ADWS -ErrorAction Stop
        $stopped = @($services | Where-Object { $_.Status -ne 'Running' })
        if ($stopped.Count -eq 0) {
            $shares = @(Get-SmbShare | Where-Object { $_.Name -in 'SYSVOL', 'NETLOGON' })
            $domain = Get-ADDomain -ErrorAction Stop
            if ($shares.Count -eq 2) { break }
            $last = 'SYSVOL and NETLOGON are not shared yet'
        }
        else { $last = 'not running yet: ' + (($stopped | ForEach-Object Name) -join ', ') }
    }
    catch { $last = $_.Exception.Message -replace '\s+', ' ' }
    $domain = $null
    Start-Sleep -Seconds 10
}
if (-not $domain) { throw "Active Directory did not come up within $TimeoutMinutes minutes. Last state: $last" }

$forest = Get-ADForest
$dc = Get-ADDomainController -Identity $env:COMPUTERNAME
$dcdiag = & dcdiag.exe 2>&1 | Out-String
$tests = @([regex]::Matches($dcdiag, '(?m)^\s*\.+ \S+ (passed|failed) test (\S+)') | ForEach-Object { [pscustomobject]@{ Test = $_.Groups[2].Value; Result = $_.Groups[1].Value } })
$passed = @($tests | Where-Object { $_.Result -eq 'passed' })
$failed = @($tests | Where-Object { $_.Result -eq 'failed' })
[pscustomobject]@{
    Phase = 'Domain'; Changed = $false; RebootRequired = $false
    Summary = "$($domain.DNSRoot) is up: forest mode $($forest.ForestMode), domain mode $($domain.DomainMode), global catalog $($dc.IsGlobalCatalog), dcdiag passed $($passed.Count) and failed $($failed.Count) tests"
    Facts = [pscustomobject]@{
        DnsRoot = $domain.DNSRoot; NetBios = $domain.NetBIOSName; ForestMode = [string]$forest.ForestMode; DomainMode = [string]$domain.DomainMode
        IsGlobalCatalog = [bool]$dc.IsGlobalCatalog; Site = $dc.Site; Shares = @(Get-SmbShare | Where-Object { $_.Name -in 'SYSVOL', 'NETLOGON' } | ForEach-Object { "$($_.Name)=$($_.Path)" })
        DcdiagPassed = @($passed | ForEach-Object Test); DcdiagFailed = @($failed | ForEach-Object Test)
    }
}
