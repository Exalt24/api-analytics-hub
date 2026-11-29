# Windows infrastructure lab

A Windows Server 2022 Evaluation machine that is built from nothing by one script, promoted to a domain controller with DNS, DHCP and Group Policy, seeded with users, and then used to run the `MspAutomation` module's Windows executor and its alert remediation runbook for real. It runs under QEMU on an ordinary Windows 11 PC with no administrator rights, so anyone with the PowerShell 7 module and the free evaluation ISO can rebuild it. Entry point: [`msp-powershell/lab/Invoke-WindowsLab.ps1`](../msp-powershell/lab/Invoke-WindowsLab.ps1).

**Built and tested against:** Windows Server 2022 Standard Evaluation, Desktop Experience (build 20348), as a single domain controller of a new forest `lab.test`, in a QEMU 11.1.0 virtual machine with the Windows Hypervisor Platform accelerator, 4 virtual CPUs and 6 GB of memory, on Windows 11 Pro. Every figure below was read back from that machine by a script, and the run logs are saved under [test-runs/](test-runs/).

## What was built and read back

| Phase | What the script does in the guest | What it reads back | Test |
|---|---|---|---|
| Install | unattended setup from an answer file the script writes, then WinRM over HTTPS | WinRM answers and `C:\lab-ready.txt` exists | the run itself |
| Domain | static address, `Install-ADDSForest` for `lab.test`; run again it changes nothing and says so | forest and domain mode, global catalog, SYSVOL and NETLOGON shares, five directory services running, `dcdiag` | [Domain.Vm.Tests.ps1](../msp-powershell/lab/tests/Domain.Vm.Tests.ps1) |
| Dns | A, CNAME and PTR records, an Active Directory integrated reverse zone, a forwarder | every record through `Resolve-DnsName` against the guest, and the zone dump | [Dns.Vm.Tests.ps1](../msp-powershell/lab/tests/Dns.Vm.Tests.ps1) |
| Dhcp | the role, its authorization in Active Directory, a scope with router, DNS and domain options, an exclusion and a reservation | `Get-DhcpServerv4Scope`, option values, exclusion, reservation and `Get-DhcpServerInDC` | [Dhcp.Vm.Tests.ps1](../msp-powershell/lab/tests/Dhcp.Vm.Tests.ps1) |
| Gpo | an OU tree (`LabCorp` with `Servers`, `Workstations`, `Users`, `Disabled`), the domain password and lockout policy, four GPOs with `New-GPO`, `Set-GPRegistryValue` and `New-GPLink` | `Get-GPInheritance`, `Get-GPRegistryValue`, an HTML `Get-GPOReport`, the registry of the domain controller after `gpupdate /force`, `gpresult` | [Gpo.Vm.Tests.ps1](../msp-powershell/lab/tests/Gpo.Vm.Tests.ps1) |
| Users | ten users and four groups from a CSV; a drift check; an undo | each user as Verified, Missing, Mismatch or Extra from a fresh read of Active Directory | [Users.Vm.Tests.ps1](../msp-powershell/lab/tests/Users.Vm.Tests.ps1) |
| Executor | PowerShell 7 and the module copied in; `Invoke-MspWindowsAction` run for real; `Invoke-MspAlertRemediation` run against the stand-in NinjaOne and ConnectWise servers with an executor that forwards to the guest | a reading of the machine before and after each action | [Executor.Vm.Tests.ps1](../msp-powershell/lab/tests/Executor.Vm.Tests.ps1) |

The data every guest script reads is one file, [`lab/data/lab.json`](../msp-powershell/lab/data/lab.json), and the seed users are [`lab_users.csv`](../msp-powershell/lab/data/lab_users.csv). `Read-LabConfig` refuses a file that contradicts itself (a record outside its zone, a reservation inside an exclusion, a GPO linked to an OU that is not in the tree, a CNAME that points at nothing).

### Results of the clean rebuild

| Phase | Took | Read back |
|---|---|---|
| Install | 4.0 min | the guest answered WinRM; QEMU was restarted 2 times by the script, once for each restart of Windows |
| Domain | 2.8 min | lab.test (LAB), forest mode Windows2016Forest, domain mode Windows2016Domain, global catalog True, 2 shares (SYSVOL, NETLOGON), dcdiag passed 24 tests and failed 2: DFSREvent, SystemLog |
| Dns | 0.0 min | created 10, updated 0, unchanged 0; read back 9 of 9 records as Verified |
| Dhcp | 0.6 min | 7 change(s); scope 10.20.30.0 is Active, 1 exclusion(s), 1 reservation(s), authorized in AD: True, leases handed out: 0 (no client machine exists on this network) |
| Gpo | 1.3 min | 24 change(s); 4 GPOs, 6 links; 4 of 4 settings read back on the DC after gpupdate |
| Users | 0.1 min | Apply Complete: 10 of 10 users Verified, 0 Missing, 0 Mismatch, 0 Extra; 26 change(s) made; seed sha256 eb6b455924aa |
| Executor | 4.5 min | direct actions verified: 6 of 6; runbook outcomes: restart-service=Remediated, clear-temp-files=Remediated, reset-dns=Remediated, resync-time=RemediationFailed, restart-service=Ticketed |
| Verify | 0.6 min | 106 VM tests passed, 0 failed, 0 skipped |

The phases ran in one go (`-Phase All`) on an empty disk, from the ISO already downloaded (5.0 GB, about 12 minutes on this connection). QEMU 11.1.0, accelerator whpx, guest Microsoft Windows Server 2022 Standard Evaluation, build 20348.

Readings worth quoting (all from the run above):

- **dcdiag.** 24 tests passed and 2 failed, `DFSREvent` and `SystemLog`: the two tests that fail when their event log holds an error or a warning from the last 24 hours. On a domain controller promoted minutes ago that is expected: the DFS Replication service logged errors 6104 (it could not register its WMI providers) and 1202 and a warning 6016 while it started on the first boot, and in the same log event 4602 says it initialized the SYSVOL replicated folder as the designated primary member; the System log holds the DHCP service's 1046 and 1059 from its first start before the authorization (event 1044, authorized and servicing clients, follows in the same second), a WinRM warning about service principal names and name lookups for `wpad`. The VM test allows exactly these two failures, requires the other tests to pass, and checks event 4602 and the running DFSR service.
- **DNS.** The first run created 10 objects (five forward records, the reverse zone `2.0.10.in-addr.arpa` and four PTR records) and set the forwarder; a second run reports `created 0, updated 0` and changes nothing.
- **Group Policy.** The domain password and lockout policy read `MinPasswordLength=0; PasswordHistoryCount=0; MaxPasswordAge=00:00:00; MinPasswordAge=00:00:00; LockoutThreshold=0` before and `{"MinPasswordLength": 12, "ComplexityEnabled": true, "PasswordHistoryCount": 24, "MaxPasswordAgeDays": 90.0, "MinPasswordAgeDays": 1.0, "LockoutThreshold": 5, "LockoutDurationMinutes": 30.0, "LockoutObservationMinutes": 30.0}` after. After `gpupdate /force` the registry of the domain controller holds the banner caption `Authorised use only`, `SMB1 = 0` and `LmCompatibilityLevel = 5`, and `gpresult /scope computer` lists the applied GPOs `Default Domain Controllers Policy, LAB-DC-Hardening, Default Domain Policy, LAB-Logon-Banner` (the Workstations and Servers policies are not applied to it, as the tests check).
- **Users.** Ten of ten users Verified after the seed; the tests then delete a user, remove a group membership, move a user to another OU and add a tagged stray account, and the drift check reports Missing, Mismatch, Mismatch and Extra each time; Apply puts it right again; Undo removes the 14 objects the seed made and leaves none.
- **Executor.** Spooler was Running as process 2852; afterwards Running as process 3708; Spooler was Stopped; afterwards Running as process 564; Spooler process 564 became 4076 through remoting. 35 files (30 older than 7 days, 9175040 bytes) before; 5 files (0 older, 1310720 bytes) after; the module said: freed 20594688 bytes. before: A record for labdc01.lab.test in the zone False, app01 cached True; after: record True, app01 cached False. w32tm could not resync and the module reported Succeeded False; w32tm said: Sending resync command to local computer The computer did not resync because no time data was available..
- **Runbook.** Against the stand-in NinjaOne and ConnectWise servers, five alerts: the service alert, the disk alert and the DNS alert were `Remediated` (each cleared only after the lab read the guest and found the fault gone), the time alert was `RemediationFailed` with a ticket that quotes w32tm, and the alert for a service that is not on the allowlist was `Ticketed` without running anything: two tickets in all.

The full read-backs are in [test-runs/2026-11-29-windows-lab-phases.txt](test-runs/2026-11-29-windows-lab-phases.txt) and [test-runs/2026-11-29-windows-lab-executor.txt](test-runs/2026-11-29-windows-lab-executor.txt); the console of the whole run and the VM Pester output are in [test-runs/2026-11-29-windows-lab-run.txt](test-runs/2026-11-29-windows-lab-run.txt). One of the four Group Policy Objects as Windows reports it: [windows-lab/gpo-report-LAB-DC-Hardening.html](windows-lab/gpo-report-LAB-DC-Hardening.html).

## What the first real run found

The executor had never run before this lab. Running it on a real Windows Server found two defects that no Linux test could see, both fixed in `MspAutomation` and both pinned:

1. **A service name turned into its first letter.** `restart-service` built its argument list with an `if` expression that returned `@($Service)`. PowerShell unrolls a one-element array out of an `if` expression, so the caller held the string `Spooler`, and splatting a string splats its characters: the first call asked for a service named `S` and failed with `Cannot find any service with service name 'S'`. The arguments now come from `Get-MspWindowsActionArgument`, which always returns an array of strings, with three Linux tests and three guards ([WindowsAction.Tests.ps1](../msp-powershell/tests/WindowsAction.Tests.ps1)).
2. **A resync that did not happen was reported as a success.** `w32tm /resync /force` exits with 0 even when it prints `The computer did not resync because no time data was available`, and the executor decided success from the exit code alone. It now also requires `completed successfully` in the output and no `did not resync` (an English-language match, noted in the code). The real run with no reachable time source is the test: the module must report `Succeeded = false` and w32tm's own words, and the runbook must then open a ticket.

## Things about the host that cost time

- **The Windows Hypervisor Platform needs the in-kernel interrupt controller.** With `kernel-irqchip=off` the installer stopped at the boot logo with every virtual CPU busy; with `kernel-irqchip=on` Setup reached its first screen in under a minute.
- **A restart of the guest inside one QEMU process stopped it** with `WHPX: Unexpected VP exit code 4`. The lab starts QEMU with `-no-reboot`, so QEMU exits when Windows restarts, and a watchdog in the script starts a new QEMU process on the same disk. Every intervention is counted in the phase result.
- **WinRM Basic authentication with `DOMAIN\user` was refused** on the guest (`Access is denied`), while the bare name before the promotion and the user principal name after it worked.
- **The module's `-ComputerName` path needs Kerberos credentials.** From a Basic-authenticated remoting session it fails with `A specified logon session does not exist`, so the direct run of the executor happens from a scheduled task of the domain administrator, as an agent on the machine would run it.
- **`Get-DhcpServerv4Lease` lists a reservation as `InactiveReservation`.** The script counts a lease only for the states `Active` and `ActiveReservation`, so the reservation is not reported as a lease.

## Run it

Needs: Windows 10 or 11 with the Windows Hypervisor Platform feature switched on (it is on when WSL 2 or Docker Desktop runs), PowerShell 7.4 or newer, Pester 5.5 or newer, [7-Zip](https://www.7-zip.org/) (to unpack QEMU's installer without installing it), 60 GB of free disk and 8 GB of free memory. No administrator rights are used anywhere.

```powershell
# a lab-only password of at least 12 characters, kept out of git (the repo's .secrets/ is ignored)
Set-Content .secrets/windows_lab_admin.txt 'ADMIN_PASSWORD=<a lab-only password>'
./msp-powershell/lab/Invoke-WindowsLab.ps1 -Phase All -LabRoot D:\lab        # download, install, build, run the executor, verify
./msp-powershell/lab/Invoke-WindowsLab.ps1 -Phase Domain -WhatIf             # what a phase would do, touching nothing
./msp-powershell/lab/Invoke-WindowsLab.ps1 -Phase Start, Verify              # boot an installed guest and run the VM tests
./msp-powershell/lab/Invoke-WindowsLab.ps1 -Phase Stop
```

Phases: `Download`, `Install`, `Start`, `Domain`, `Dns`, `Dhcp`, `Gpo`, `Users`, `Executor`, `Verify`, `Stop`, `All`. Every phase after `Install` is safe to run again.

**Runbook**

- *Rebuild from nothing:* `Stop`, delete `<LabRoot>/vm/`, then `-Phase All`. The ISO and QEMU in `<LabRoot>/dl` and `<LabRoot>/qemu` are kept. The evaluation licence lasts 180 days.
- *Undo the users:* run the guest script with `-Mode Undo` (it removes only what carries the `lab-seed` tag in its description) and `-Mode Apply` to seed again. The tests do exactly that.
- *Look at the guest:* `Get-LabVmStatus` reads the QEMU monitor; `Send-LabMonitorCommand -Command 'screendump file.ppm'` takes a screenshot; RDP is forwarded to `127.0.0.1:13389`.
- *If the guest does not answer:* the script prints the watchdog's interventions; `<LabRoot>/logs/qemu-stderr.txt` holds QEMU's own messages.

## What runs in CI and what does not

The Linux job runs the pure parts: reading and refusing `lab.json` and the users file, the seed hash, the drift comparison and completion report, the answer file, the QEMU command line, the reading of the monitor, the address arithmetic (300 seeded random cases against an independent calculation), and the argument building of the executor ([WindowsLab.Tests.ps1](../msp-powershell/tests/WindowsLab.Tests.ps1), 57 guards in [mutation_check_msp_powershell.py](../tests/mutation_check_msp_powershell.py)). PSScriptAnalyzer runs over every lab file too. The tests that need the guest, in [`lab/tests/`](../msp-powershell/lab/tests), are local only: a Windows virtual machine cannot run on a hosted Linux runner, and the shared Actions minutes are not spent on one. The Linux run of the commit that added the lab ([run 46231010614](https://github.com/Exalt24/api-analytics-hub/actions/runs/46231010614), saved in [test-runs/2026-11-29-windows-lab-ci.txt](test-runs/2026-11-29-windows-lab-ci.txt)): PSScriptAnalyzer 0 findings over 79 files, 830 Pester tests passed (1 skipped, the one that needs Windows), and all 362 guards broken on purpose were caught.

## Honest limits

- **One machine.** There is one domain controller and no domain member, so no second domain controller, no replication partner, no domain-joined client and no Group Policy applied to a workstation or member server: the Workstations and Servers GPOs were created, linked and read back, and only the policies linked to the domain and the Domain Controllers OU took effect, on the domain controller itself.
- **No lease.** There is no second machine on the DHCP scope's network, so no client ever asked for an address. What is shown is the configuration and the authorization in Active Directory; the lease table holds only the reservation, as `InactiveReservation`.
- **No time source.** The guest reaches only the host's gateway address, and the host's UDP port 123 belongs to its own Windows Time service, so no NTP server could be offered to it. `resync-time` ran only in the failure case, where it now reports the failure correctly; its success branch has not run.
- **Not under an agent.** The executor ran from a scheduled task and from remoting, not from a NinjaOne agent, and the NinjaOne and ConnectWise servers in the runbook run are the stand-in servers the module's tests use. The runbook cleared its alerts the way NinjaOne's monitor would, and only after reading the guest and finding the fault gone.
- **Evaluation licence, no hardware.** An evaluation copy of Windows Server 2022 in a virtual machine: no physical server, no Hyper-V host (the host PC's user has no administrator rights), no storage array, no backup, no second site.
- **Password policy.** The domain password and lockout policy is set with `Set-ADDefaultDomainPasswordPolicy`, which writes the domain's policy attributes (the values the Default Domain Policy's account policies control) and is read back from them; the Default Domain Policy GPO's own security template was not edited.
- **Windows Server 2016 and 2019** were not run: only Server 2022.

## Files

| Path | What it is |
|---|---|
| `msp-powershell/lab/Invoke-WindowsLab.ps1` | the entry script and its phases |
| `msp-powershell/lab/WindowsLab.Lib.ps1`, `LabVmStatus.Lib.ps1` | the answer file, the QEMU command line, the WinRM session, the monitor |
| `msp-powershell/lab/Invoke-LabExecutor.ps1` | the Executor phase, host side |
| `msp-powershell/lab/guest/` | the scripts that run inside the guest, and `LabConfig.Lib.ps1` (the pure part) |
| `msp-powershell/lab/data/` | `lab.json` and `lab_users.csv` |
| `msp-powershell/lab/tests/` | the VM tests (local only) |
| `docs/test-runs/2026-11-29-windows-lab-*.txt` | the dated run logs |
