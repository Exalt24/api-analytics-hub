# Disaster recovery lab

`dr-lab/` holds two small things a disaster recovery engagement is made of: a script that builds and checks protection groups in bulk through a replication manager's REST API, and an iSCSI storage drill driven by Ansible. It exists to answer what a customer asks before a failover: which machines are protected, are they inside their target, when was the last test, and does a test leave production alone.

```bash
# the protection group script, against the stand-in manager
python dr-lab/zvm_standin.py --port 9669 &
pwsh dr-lab/Invoke-VpgFactory.ps1 -Mode Plan -PlanCsv dr-lab/sample-plan.csv      # conflicts listed, nothing changed
pwsh dr-lab/Invoke-VpgFactory.ps1 -Mode Apply -PlanCsv dr-lab/sample-plan.csv
pwsh dr-lab/Invoke-VpgFactory.ps1 -Mode Assess -OutDir out                        # findings.csv and assessment.md
pwsh dr-lab/Invoke-VpgFactory.ps1 -Mode FailoverTest
pwsh dr-lab/Invoke-VpgFactory.ps1 -Mode AsBuilt -OutDir out                       # as-built.md with a runbook per group

# the iSCSI drill
cd dr-lab/iscsi && docker build -t drlab-iscsi . && docker run --rm drlab-iscsi
docker run --rm drlab-iscsi bash /lab/ansible/mutants.sh
```

## What is in it

- **The stand-in manager** (`zvm_standin.py`). A standard library HTTP server that answers the calls the script makes: `session/add` with basic sign-in and an `x-zerto-session` response header, `localsite`, `peersites`, the machine inventory, the `vpgsettings` create, PUT and commit flow, `vpgs`, `vpgs/{id}/FailoverTest` and its stop. The paths and header names follow what the public ZertoApiWrapper PowerShell module calls. The limits it enforces (RPO from 60 to 86400 seconds, journal history from 1 to 720 hours, one test at a time per group, a machine in one group only) are this file's own rules, not vendor documentation. It is not Zerto and was never pointed at a real replication manager.
- **The script** (`Invoke-VpgFactory.ps1`, PowerShell 7). `Plan` reads a CSV and the inventory and names every conflict: a name used twice, a machine that is not in the inventory, a machine claimed by two rows or already protected by another group, an RPO or journal outside the range. `Apply` creates the clean rows, leaves the conflicts alone, and counts a group as verified only after reading it back with the planned name, target and size; a second run creates nothing. `Assess` reads every group and writes findings: RPO over target, no failover test, a test older than the limit, a failed test, a short journal and machines in no group. `FailoverTest` tests each group whose last test is missing or old, and reports a group that is already testing as busy. `AsBuilt` writes the as-built table and a runbook per group from the live values.
- **The iSCSI drill** (`iscsi/`). A `tgt` target with a production and a replica LUN is set up by an Ansible playbook that reads the current state first, so a second run changes nothing. The drill then runs from the initiator side only (`qemu-io` and `qemu-img` over iSCSI, userspace libiscsi, because the Docker Desktop kernel has no iSCSI initiator module): discovery, a known pattern written to production, replication to the replica, a byte for byte compare of both LUNs, a failover test on a throwaway overlay that leaves the replica identical to production, then a live failover after which the replica carries the new write and production keeps the old state.

## How it is tested

- **20 tests** (`dr-lab/tests/`) start the stand-in on a free port and run the script as a person would: the stand-in's own rules (no session, wrong password, ranges, a duplicate group, a machine in two groups, a stop with no start), each kind of plan conflict, apply and its read back (including a group the manager stores one second off the plan), a second apply, a test that finds findings and clears them, an aged test that comes back, a busy group, the as-built text, and 120 groups of three machines at once from an inventory of 400.
- **30 deliberate breakages** (`dr-lab/mutants.py`) each change one rule in the stand-in or the script and run the tests on the copy: 30 of 30 turned a test red. The full output is in `docs/test-runs/2026-12-15-dr-lab-mutants.txt`.
- **6 breakages of the iSCSI drill** (`iscsi/ansible/mutants.sh`): the replication step skipped, a test that writes to the replica, an access rule for the wrong address, a replica smaller than production, a pattern never written, and a live failover that writes to production. 6 of 6 turned the drill red. The first run of this set found that `qemu-io` prints the read line even when a pattern check fails, so the read back counted lines instead of checking the pattern and two breakages survived; the read back now fails on the pattern message.
- A saved run of the drill and of the breakages: `docs/test-runs/2026-12-15-dr-lab-iscsi-ansible.txt`.

## Not tested on

A real Zerto Virtual Manager, vCenter, Hyper-V or SCVMM host (this PC's user has no administrator rights, so there is no hypervisor to protect), a real recovery site, journal and checkpoint behaviour, re-IP applied to a running machine, a second storage array or a Fibre Channel fabric. The iSCSI drill has one target daemon on one machine, and a failover here is a LUN write, not a machine boot.
