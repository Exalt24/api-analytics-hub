# File server (NAS) lab

`nas-lab/` is a small file server in one container: Samba shares opened by group, dated snapshots with a checksum manifest, a backup check that names what is wrong, a restore that refuses a damaged snapshot, an access report and an offboarding step. It exists to answer the questions an office asks of its file server: who can open what, can a deleted file come back, would the backup actually restore, and what happens to a leaver's files.

```bash
cd nas-lab && docker compose up -d --build --wait     # no port is published; everything is reached from inside the container
docker exec naslab-nas /lab/bin/backup.sh              # SNAP_TS and KEEP are optional
docker exec naslab-nas /lab/bin/verify_backup.sh       # exit 0 fine, 1 a problem is named, 2 the check could not run
docker exec naslab-nas /lab/bin/restore.sh latest finance/budget/q1.txt    # or "latest ."
docker exec naslab-nas /lab/bin/access_report.sh       # share,user,access,account as CSV
docker exec naslab-nas /lab/bin/offboard.sh bob carol  # leaver, then the person who inherits the files
```

## What is in it

- **Shares by group** (`smb.conf`). Finance is opened and written only by the finance group, Shared by all staff, Policies read by staff and written only by IT, IT only by IT. SMB 3 with encryption required, no guest, no anonymous listing, `hide unreadable`. A delete on Finance or Shared moves the file to `.recycle/<user>` instead of removing it.
- **Accounts from one file** (`access.csv`: user, groups, active or disabled). The entrypoint creates the groups and accounts from it, so the record of intended access and the running server start from the same list. One account is disabled on purpose.
- **Snapshots** (`backup.sh`). A dated copy of the whole tree where an unchanged file is a hard link to the previous snapshot, written under a `.partial` name and renamed only when the copy and its sha256 manifest are complete. Keeps the newest N.
- **The backup check** (`verify_backup.sh`). Fails when no snapshot exists, when the newest is older than the limit, when it has no manifest, or when any file no longer matches the manifest. A half written snapshot is never counted as the newest.
- **Restore** (`restore.sh`). One file, one folder or the whole tree. The snapshot is checked against its manifest before anything is copied, so a damaged snapshot cannot overwrite a good live file; what lands is checked again; owner, group and mode come back. A path that leaves the tree, a missing snapshot and a missing file are refused.
- **Access report** (`access_report.sh`). Read from the live Samba configuration and the live group membership: for each share, who can read, who can change, and whether the account is active or disabled.
- **Offboarding** (`offboard.sh`). Disables the account, removes it from every group, hands every file it owns to a named person and writes one line to a log. It refuses an unknown account, an unknown heir and an heir who is the leaver, and changes nothing when it refuses.

## What the first runs found

- A same size edit made inside one second of the previous one was treated as unchanged and shared with the old snapshot, because rsync rounds modification times to the second by default. `--modify-window=-1` compares them exactly; a test rewrites a file with the same size and checks the two snapshots hold different copies.
- The first restore copied the file back and checked it afterwards, so a damaged snapshot replaced a good live file before the mismatch was reported. It now checks the snapshot first and the test confirms the live file is untouched.
- The Samba VFS modules (the recycle bin) are a separate Debian package, so the first container started and refused the shares with a bare "bad network name".

## How it is tested

`tests/test_nas_lab.py` (17 tests) uses a real Samba server and signs in the way a person's computer does (`smbclient`, an account, a password), so a rule is shown by being allowed or refused, never by reading the config: each share against each account, a wrong password, an anonymous visit, a disabled account, the recycle folder, the access report, shared and changed files between snapshots, one file and the whole tree restored after a deliberate wipe (listing, owners, modes and every checksum compared), a damaged snapshot, retention, the backup check against a fresh, an old, a damaged, a partial and an empty backup folder, and offboarding. `tests/mutation_check_nas_lab.py` breaks 17 rules one at a time in a temporary copy of the lab and demands a red test: 17 of 17 were caught on the final run ([run](test-runs/2026-12-13-nas-lab-mutation.txt), [tests](test-runs/2026-12-13-nas-lab-pytest.txt)). The tests skip when Docker is not available.

## Limits

One container and one disk: the snapshots sit on a second volume of the same machine, so this shows the method and the proof, not an off site copy. It is Samba, not a vendor NAS appliance (no web console, no RAID, no snapshots at the file system level). Accounts are local to the server, not Active Directory (the domain controller work is in [windows-lab.md](windows-lab.md)). The passwords in `access.csv` are made up for the lab.
