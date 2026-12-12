"""The file server lab (nas-lab/): group based shares, snapshots, a proven restore, offboarding.

Everything runs against a real Samba server in a container, reached the way a person's computer
reaches it (smbclient, an account and a password), so a rule is proven by being refused or
allowed, never by reading the config. The whole module skips when Docker is not available.

NAS_LAB_DIR points the tests at another copy of the lab; tests/mutation_check_nas_lab.py uses
that to break one rule at a time in a temporary copy and check that a test goes red.
"""

from __future__ import annotations

import csv
import hashlib
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

LAB = Path(os.environ.get("NAS_LAB_DIR") or Path(__file__).resolve().parent.parent / "nas-lab")
CONTAINER = "naslab-nas"
PW = {r["user"]: r["password"] for r in csv.DictReader(open(LAB / "access.csv", encoding="utf-8"))}


def _docker_ok() -> bool:
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(not _docker_ok(), reason="Docker is not available")


def _run(cmd: list[str], cwd: Path | None = None, check: bool = False, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=check, timeout=timeout)


def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return _run(["docker", "compose", *args], cwd=LAB, check=check, timeout=600)


def dx(*cmd: str, env: dict | None = None, check: bool = False) -> subprocess.CompletedProcess:
    e = []
    for k, v in (env or {}).items():
        e += ["-e", f"{k}={v}"]
    return _run(["docker", "exec", *e, CONTAINER, *cmd], check=check, timeout=120)


def sh(script: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return dx("bash", "-c", script, env=env)


def smb(user: str, share: str, command: str, password: str | None = None) -> subprocess.CompletedProcess:
    pw = PW[user] if password is None else password
    return dx("smbclient", f"//localhost/{share}", "-U", f"{user}%{pw}", "-c", command)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture(scope="module", autouse=True)
def lab():
    compose("down", "-v", check=False)
    compose("up", "-d", "--build", "--wait")
    yield
    compose("down", "-v", check=False)


def test_only_the_finance_group_opens_finance():
    assert smb("alice", "Finance", "mkdir budget; put /etc/hostname budget/q1.txt; ls budget").returncode == 0
    for user in ("bob", "carol", "dave"):
        r = smb(user, "Finance", "ls")
        assert r.returncode != 0, user
        assert "NT_STATUS" in (r.stdout + r.stderr), user


def test_every_staff_member_writes_to_shared_and_a_disabled_account_cannot_connect():
    assert smb("bob", "Shared", "put /etc/hostname bob.txt").returncode == 0
    assert smb("carol", "Shared", "put /etc/hostname carol.txt").returncode == 0
    r = smb("dave", "Shared", "ls")
    assert r.returncode != 0
    assert "ACCOUNT_DISABLED" in (r.stdout + r.stderr)


def test_policies_are_readable_by_staff_and_writable_only_by_it():
    assert smb("carol", "Policies", "put /etc/hostname password-policy.txt").returncode == 0
    assert smb("bob", "Policies", "get password-policy.txt /tmp/pp.txt").returncode == 0
    r = smb("bob", "Policies", "put /etc/hostname bobs-edit.txt")
    assert r.returncode != 0 and "ACCESS_DENIED" in (r.stdout + r.stderr)
    r = smb("alice", "Policies", "put /etc/hostname alices-edit.txt")
    assert r.returncode != 0 and "ACCESS_DENIED" in (r.stdout + r.stderr)


def test_the_it_share_is_only_for_it():
    assert smb("carol", "IT", "put /etc/hostname runbook.txt").returncode == 0
    for user in ("alice", "bob"):
        r = smb(user, "IT", "ls")
        assert r.returncode != 0 and "ACCESS_DENIED" in (r.stdout + r.stderr), user


def test_a_wrong_password_and_an_anonymous_visit_are_refused():
    r = smb("alice", "Finance", "ls", password="not-the-password")
    assert r.returncode != 0 and "LOGON_FAILURE" in (r.stdout + r.stderr)
    r = dx("smbclient", "//localhost/Shared", "-N", "-c", "ls")
    assert r.returncode != 0


def test_a_deleted_file_lands_in_the_recycle_folder_of_the_person_who_deleted_it():
    assert smb("bob", "Shared", "put /etc/hostname oops.txt").returncode == 0
    assert smb("bob", "Shared", "rm oops.txt").returncode == 0
    r = sh("find /srv/nas/shared/.recycle -name 'oops.txt*' | head -n 1")
    assert "/.recycle/bob/oops.txt" in r.stdout


def test_the_access_report_lists_who_can_change_what_and_marks_the_disabled_account():
    rows = list(csv.DictReader(sh("/lab/bin/access_report.sh").stdout.splitlines()))
    got = {(r["share"], r["user"]): (r["access"], r["account"]) for r in rows}
    assert got[("Finance", "alice")] == ("change", "active")
    assert ("Finance", "bob") not in got and ("Finance", "carol") not in got
    assert got[("Policies", "carol")] == ("change", "active")
    assert got[("Policies", "bob")] == ("read", "active")
    assert got[("Shared", "dave")] == ("change", "disabled")
    assert {u for s, u in got if s == "IT"} == {"carol"}


def test_a_snapshot_shares_unchanged_files_and_stores_changed_ones_again():
    sh("echo one > /srv/nas/shared/stable.txt; echo one > /srv/nas/shared/moving.txt")
    assert dx("/lab/bin/backup.sh", env={"SNAP_TS": "20261201T000000Z"}).returncode == 0
    sh("echo two > /srv/nas/shared/moving.txt")
    assert dx("/lab/bin/backup.sh", env={"SNAP_TS": "20261202T000000Z"}).returncode == 0
    inode = lambda snap, f: sh(f"stat -c %i /backup/{snap}/shared/{f}").stdout.strip()
    assert inode("20261201T000000Z", "stable.txt") == inode("20261202T000000Z", "stable.txt")
    assert inode("20261201T000000Z", "moving.txt") != inode("20261202T000000Z", "moving.txt")
    manifest = sh("cat /backup/20261202T000000Z.manifest").stdout
    assert f"{sha('two' + chr(10))}  ./shared/moving.txt" in manifest


def test_one_deleted_file_comes_back_with_its_owner_group_and_mode():
    before = sh("stat -c '%U %G %a' /srv/nas/finance/budget/q1.txt").stdout.strip()
    assert dx("/lab/bin/backup.sh", env={"SNAP_TS": "20261203T000000Z"}).returncode == 0
    sh("rm /srv/nas/finance/budget/q1.txt")
    r = dx("/lab/bin/restore.sh", "20261203T000000Z", "finance/budget/q1.txt")
    assert r.returncode == 0, r.stdout + r.stderr
    assert sh("stat -c '%U %G %a' /srv/nas/finance/budget/q1.txt").stdout.strip() == before
    assert smb("alice", "Finance", "get budget/q1.txt /tmp/back.txt").returncode == 0


def test_restore_refuses_a_path_outside_the_tree_and_a_missing_snapshot():
    sh("echo outside > /backup/outside.txt")  # a file that exists one level above the snapshot
    assert dx("/lab/bin/restore.sh", "20261203T000000Z", "../outside.txt").returncode == 2
    assert not sh("ls /srv/outside.txt 2>/dev/null").stdout.strip()
    sh("rm /backup/outside.txt")
    assert dx("/lab/bin/restore.sh", "20991231T000000Z", "shared").returncode == 2
    assert dx("/lab/bin/restore.sh", "20261203T000000Z", "shared/nothing-here.txt").returncode == 2


def test_the_whole_tree_is_rebuilt_after_a_total_loss_and_people_can_work_again():
    assert dx("/lab/bin/backup.sh", env={"SNAP_TS": "20261204T000000Z"}).returncode == 0
    listing = "find /srv/nas -not -path '*/.recycle*' -printf '%P %U %G %m %y\\n' | sort"
    hashes = "cd /srv/nas && find . -type f -not -path './.recycle/*' -print0 | sort -z | xargs -0 sha256sum"
    want_listing, want_hashes = sh(listing).stdout, sh(hashes).stdout
    assert want_listing and want_hashes
    sh("find /srv/nas -mindepth 1 -delete")
    assert sh("ls -A /srv/nas | wc -l").stdout.strip() == "0"
    r = dx("/lab/bin/restore.sh", "latest", ".")
    assert r.returncode == 0, r.stdout + r.stderr
    assert sh(listing).stdout == want_listing
    assert sh(hashes).stdout == want_hashes
    assert smb("bob", "Shared", "put /etc/hostname after-restore.txt").returncode == 0


def test_restore_refuses_a_snapshot_that_no_longer_matches_its_manifest():
    assert dx("/lab/bin/backup.sh", env={"SNAP_TS": "20261205T000000Z"}).returncode == 0
    live_before = sh("sha256sum /srv/nas/shared/stable.txt").stdout
    sh("echo tampered >> /backup/20261205T000000Z/shared/stable.txt")
    r = dx("/lab/bin/restore.sh", "20261205T000000Z", "shared/stable.txt")
    assert r.returncode == 1 and "MISMATCH" in r.stderr
    # the damaged copy must not have replaced the good live file
    assert sh("sha256sum /srv/nas/shared/stable.txt").stdout == live_before
    sh("echo one > /backup/20261205T000000Z/shared/stable.txt")


def test_the_backup_check_passes_a_fresh_snapshot_and_names_each_problem():
    day = "20261206T000000Z"
    assert dx("/lab/bin/backup.sh", env={"SNAP_TS": day}).returncode == 0
    taken = int(sh(f"date -u -d '2026-12-06 00:00:00' +%s").stdout)
    ok = dx("/lab/bin/verify_backup.sh", env={"NOW": str(taken + 3600)})
    assert ok.returncode == 0 and ok.stdout.startswith("OK snapshot " + day)
    old = dx("/lab/bin/verify_backup.sh", env={"NOW": str(taken + 4 * 86400)})
    assert old.returncode == 1 and "seconds old" in old.stdout
    sh(f"echo flipped >> /backup/{day}/shared/stable.txt")
    bad = dx("/lab/bin/verify_backup.sh", env={"NOW": str(taken + 3600)})
    assert bad.returncode == 1 and "no longer matches" in bad.stdout
    sh(f"echo one > /backup/{day}/shared/stable.txt")
    # a half written snapshot is never the newest backup
    sh("mkdir -p /backup/20261231T000000Z.partial")
    still = dx("/lab/bin/verify_backup.sh", env={"NOW": str(taken + 3600)})
    assert still.returncode == 0 and day in still.stdout
    sh("rm -rf /backup/20261231T000000Z.partial")


def test_the_backup_check_reports_that_no_snapshot_exists():
    sh("mkdir -p /tmp/emptybackup")
    r = dx("/lab/bin/verify_backup.sh", env={"BACKUP_ROOT": "/tmp/emptybackup"})
    assert r.returncode == 1 and "no snapshot exists" in r.stdout


def test_only_the_newest_snapshots_are_kept():
    for i in range(7, 10):
        assert dx("/lab/bin/backup.sh", env={"SNAP_TS": f"2026120{i}T000000Z", "KEEP": "3"}).returncode == 0
    kept = sh("ls -1d /backup/2*Z").stdout.split()
    assert [Path(k).name for k in kept] == ["20261207T000000Z", "20261208T000000Z", "20261209T000000Z"]
    assert not sh("ls /backup/20261206T000000Z.manifest 2>/dev/null").stdout.strip()


def test_offboarding_disables_the_account_removes_its_groups_and_hands_over_the_files():
    assert smb("bob", "Shared", "put /etc/hostname bobs-report.txt").returncode == 0
    assert sh("stat -c %U /srv/nas/shared/bobs-report.txt").stdout.strip() == "bob"
    r = dx("/lab/bin/offboard.sh", "bob", "carol")
    assert r.returncode == 0, r.stdout + r.stderr
    login = smb("bob", "Shared", "ls")
    assert login.returncode != 0 and "ACCOUNT_DISABLED" in (login.stdout + login.stderr)
    assert sh("id -nG bob").stdout.split() == ["bob"]
    assert sh("find /srv/nas -user bob | wc -l").stdout.strip() == "0"
    assert sh("stat -c %U /srv/nas/shared/bobs-report.txt").stdout.strip() == "carol"
    assert "offboarded bob" in sh("cat /lab/offboarding.log").stdout
    rows = list(csv.DictReader(sh("/lab/bin/access_report.sh").stdout.splitlines()))
    assert not [r for r in rows if r["user"] == "bob"]


def test_offboarding_refuses_an_unknown_account_and_an_heir_who_is_the_leaver():
    assert dx("/lab/bin/offboard.sh", "nobody-here", "carol").returncode == 2
    assert dx("/lab/bin/offboard.sh", "alice", "alice").returncode == 2
    assert dx("/lab/bin/offboard.sh", "alice", "nobody-here").returncode == 2
    assert smb("alice", "Finance", "ls").returncode == 0, "a refused offboarding must change nothing"


OFFSITE_SNAP = "20261210T000000Z"


def test_a_snapshot_is_copied_off_site_read_back_and_verified():
    sh("echo offsite-one > /srv/nas/shared/offsite.txt; chown carol:it /srv/nas/shared/offsite.txt; chmod 640 /srv/nas/shared/offsite.txt")
    assert dx("/lab/bin/backup.sh", env={"SNAP_TS": OFFSITE_SNAP}).returncode == 0
    r = dx("/lab/bin/offsite.sh", "push", OFFSITE_SNAP)
    assert r.returncode == 0 and r.stdout.startswith("OK snapshot " + OFFSITE_SNAP), r.stdout + r.stderr
    v = dx("/lab/bin/offsite.sh", "verify", OFFSITE_SNAP)
    assert v.returncode == 0 and "matches its checksum" in v.stdout, v.stdout + v.stderr
    assert OFFSITE_SNAP + ".tar" in dx("/lab/bin/offsite.sh", "rclone", "lsf", "offsite:naslab-offsite").stdout


def test_a_damaged_copy_in_the_bucket_is_named_by_verify_and_refused_by_pull():
    sh(f"rm -rf /tmp/x && mkdir /tmp/x && cp -a /backup/{OFFSITE_SNAP}/. /tmp/x/ && echo flipped >> /tmp/x/shared/offsite.txt"
       f" && tar -C /tmp/x --acls --xattrs -cf /tmp/x.tar . && /lab/bin/offsite.sh rclone copyto /tmp/x.tar offsite:naslab-offsite/{OFFSITE_SNAP}.tar")
    v = dx("/lab/bin/offsite.sh", "verify", OFFSITE_SNAP)
    assert v.returncode == 1 and "no longer matches its checksum" in v.stdout
    sh(f"mv /backup/{OFFSITE_SNAP} /backup/hold-snap; mv /backup/{OFFSITE_SNAP}.manifest /backup/hold-snap.manifest")
    p = dx("/lab/bin/offsite.sh", "pull", OFFSITE_SNAP)
    assert p.returncode == 1 and "MISMATCH" in p.stderr
    assert not sh(f"ls -d /backup/{OFFSITE_SNAP}* 2>/dev/null").stdout.strip(), "a damaged copy must not be kept"
    sh(f"mv /backup/hold-snap /backup/{OFFSITE_SNAP}; mv /backup/hold-snap.manifest /backup/{OFFSITE_SNAP}.manifest")
    assert dx("/lab/bin/offsite.sh", "push", OFFSITE_SNAP).returncode == 0
    assert dx("/lab/bin/offsite.sh", "verify", OFFSITE_SNAP).returncode == 0


def test_a_snapshot_comes_back_from_the_bucket_after_the_local_backup_is_lost_with_owners_kept():
    f = f"/backup/{OFFSITE_SNAP}/shared/offsite.txt"
    before = sh(f"stat -c '%U %G %a' {f}").stdout.strip()
    assert before == "carol it 640"
    sh(f"rm -rf /backup/{OFFSITE_SNAP} /backup/{OFFSITE_SNAP}.manifest")
    p = dx("/lab/bin/offsite.sh", "pull", "latest")
    assert p.returncode == 0 and OFFSITE_SNAP in p.stdout, p.stdout + p.stderr
    assert sh(f"stat -c '%U %G %a' {f}").stdout.strip() == before
    assert dx("/lab/bin/offsite.sh", "pull", OFFSITE_SNAP).returncode == 3
    sh("rm /srv/nas/shared/offsite.txt")
    r = dx("/lab/bin/restore.sh", OFFSITE_SNAP, "shared/offsite.txt")
    assert r.returncode == 0, r.stdout + r.stderr
    assert sh("cat /srv/nas/shared/offsite.txt").stdout.strip() == "offsite-one"