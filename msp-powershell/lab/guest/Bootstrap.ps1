# Runs once INSIDE the guest, at the first sign-in of the unattended install, from the answer-file disc. It makes the guest reachable and leaves everything else to the lab phases:
# WinRM over HTTPS with a self-signed certificate (the host reaches it through a forwarded local port), a firewall rule for that port only, and a few settings that stop the first sign-in prompts.
# Safe to run twice. Its log is C:\Windows\Temp\lab-bootstrap.log.
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
Start-Transcript -Path 'C:\Windows\Temp\lab-bootstrap.log' -Append | Out-Null
try {
    Get-NetConnectionProfile | Set-NetConnectionProfile -NetworkCategory Private -ErrorAction SilentlyContinue
    Enable-PSRemoting -Force -SkipNetworkProfileCheck | Out-Null

    $existing = Get-ChildItem -Path WSMan:\localhost\Listener | Where-Object { $_.Keys -contains 'Transport=HTTPS' }
    if (-not $existing) {
        $cert = New-SelfSignedCertificate -DnsName $env:COMPUTERNAME, 'localhost' -CertStoreLocation Cert:\LocalMachine\My -NotAfter (Get-Date).AddYears(2)
        New-Item -Path WSMan:\localhost\Listener -Transport HTTPS -Address * -CertificateThumbPrint $cert.Thumbprint -Force | Out-Null
    }
    Set-Item -Path WSMan:\localhost\Service\Auth\Basic -Value $true
    Set-Item -Path WSMan:\localhost\MaxTimeoutms -Value 1800000
    if (-not (Get-NetFirewallRule -DisplayName 'Lab WinRM HTTPS' -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName 'Lab WinRM HTTPS' -Direction Inbound -Protocol TCP -LocalPort 5986 -Action Allow | Out-Null
    }

    # A throwaway guest: no password expiry for the lab Administrator, no shutdown reason prompt, no Server Manager at sign-in, no Internet Explorer first-run.
    & net.exe accounts /maxpwage:unlimited | Out-Null
    $reliability = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows NT\Reliability'
    New-Item -Path $reliability -Force | Out-Null
    Set-ItemProperty -Path $reliability -Name ShutdownReasonOn -Value 0 -Type DWord
    Set-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\ServerManager' -Name DoNotOpenServerManagerAtLogon -Value 1 -Type DWord -ErrorAction SilentlyContinue
    Set-Service -Name W32Time -StartupType Automatic
    Start-Service -Name W32Time -ErrorAction SilentlyContinue

    Set-Content -Path 'C:\lab-ready.txt' -Value ('bootstrap finished ' + (Get-Date -Format 'o'))
    Write-Output 'bootstrap finished'
}
catch {
    Set-Content -Path 'C:\lab-bootstrap-failed.txt' -Value ($_ | Out-String)
    throw
}
finally { Stop-Transcript | Out-Null }
