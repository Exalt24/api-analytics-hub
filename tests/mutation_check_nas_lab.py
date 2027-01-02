"""Break one rule of the file server lab at a time, in a temporary copy, and check that a test goes red.

    python tests/mutation_check_nas_lab.py            # every breakage
    python tests/mutation_check_nas_lab.py 0 5        # breakages 0 to 4

The lab in nas-lab/ is never edited: each run copies it to a temporary folder and points the
tests at the copy with NAS_LAB_DIR. A breakage that leaves the tests green is a rule nothing
checks, and the script exits 1 naming it. Exit 2 means the lab could not be started at all.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LAB = HERE.parent / "nas-lab"

# (file, text that must be present, what it is replaced with, what the breakage models)
MUTANTS = [
    ("smb.conf", "valid users = @finance", "valid users = @staff", "Finance opened to all staff"),
    ("smb.conf", "   write list = @it\n   read only = yes\n   force group = it\n   create mask = 0664",
     "   write list = @staff\n   read only = yes\n   force group = it\n   create mask = 0664", "Policies writable by staff"),
    ("smb.conf", "vfs objects = recycle", "vfs objects =", "deletes no longer kept"),
    ("smb.conf", "[IT]\n   path = /srv/nas/it\n   valid users = @it", "[IT]\n   path = /srv/nas/it\n   valid users = @staff", "IT share opened to staff"),
    ("bin/entrypoint.sh", 'smbpasswd -d "$user"', 'smbpasswd -e "$user"', "a disabled account left enabled"),
    ("bin/backup.sh", "${prev:+--link-dest=\"$prev\"}", "", "snapshots no longer share unchanged files"),
    ("bin/backup.sh", "--modify-window=-1", "", "same size edit inside one second missed"),
    ("bin/backup.sh", "rsync -aHAX", "rsync -rl", "owner, group and mode not kept"),
    ("bin/backup.sh", '"-$KEEP"', '"-99"', "old snapshots never pruned"),
    ("bin/verify_backup.sh", 'if [ "$age" -gt "$MAX_AGE" ]', 'if [ "$age" -lt "$MAX_AGE" ]', "age limit inverted"),
    ("bin/verify_backup.sh", 'sha256sum --quiet -c "$latest.manifest"', 'true "$latest.manifest"', "manifest never compared"),
    ("bin/verify_backup.sh", "2*Z", "2*", "a half written snapshot counted as the newest"),
    ("bin/restore.sh", 'if ! ( cd "$DEST/$snap" && sha256sum --quiet -c "$wanted" )', "if false", "snapshot not checked before it is copied back"),
    ("bin/restore.sh", "/*|*..*) echo", "/*) echo", "path outside the tree allowed"),
    ("bin/offboard.sh", 'smbpasswd -d "$leaver" >/dev/null', "true", "leaver's account left enabled"),
    ("bin/offboard.sh", 'gpasswd -d "$leaver" "$g" >/dev/null', "true", "leaver left in the groups"),
    ("bin/offboard.sh", 'find "$ROOT" -user "$leaver" -exec chown -h "$heir" {} +', "true", "files left owned by the closed account"),
    ("bin/offsite.sh", '  $RC copyto "$tmp/$snap.tar.sha256" "offsite:$BUCKET/$snap.tar.sha256"\n', "", "no checksum stored beside the off site copy"),
    ("bin/offsite.sh", 'if [ "$want" != "$got" ]; then echo "PROBLEM the copy of $snap in the bucket no longer', 'if false; then echo "PROBLEM the copy of $snap in the bucket no longer', "a damaged off site copy never noticed"),
    ("bin/offsite.sh", 'if ! ( cd "$DEST/$snap.partial" && sha256sum --quiet -c "$DEST/$snap.manifest.partial" )', "if false", "a damaged off site copy kept after the pull"),
    ("bin/offsite.sh", "--acls --xattrs --numeric-owner -cf", "--acls --xattrs --owner=0 --group=0 -cf", "owner and group lost on the way to the bucket"),]


def run_one(index: int) -> tuple[bool, str]:
    rel, old, new, what = MUTANTS[index][0], MUTANTS[index][1], MUTANTS[index][2], MUTANTS[index][3]
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "nas-lab"
        shutil.copytree(LAB, copy)
        target = copy / rel
        text = target.read_text(encoding="utf-8")
        if old not in text:
            return False, f"mutant {index} ({what}): the text to break is not in {rel}, the harness is out of date"
        target.write_text(text.replace(old, new), encoding="utf-8", newline="\n")
        env = dict(os.environ, NAS_LAB_DIR=str(copy))
        r = subprocess.run([sys.executable, "-m", "pytest", str(HERE / "test_nas_lab.py"), "-q", "-x", "-p", "no:cacheprovider"],
                           env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=540)
        out = r.stdout + r.stderr
        if r.returncode == 0:
            return False, f"mutant {index} SURVIVED ({what}): the tests stayed green"
        failed = [ln for ln in out.splitlines() if ln.startswith("FAILED") or ln.startswith("ERROR")]
        return True, f"mutant {index} killed ({what}): {failed[0][:110] if failed else 'a test failed'}"


def main() -> int:
    lo = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    hi = int(sys.argv[2]) if len(sys.argv) > 2 else len(MUTANTS)
    survivors = 0
    for i in range(lo, min(hi, len(MUTANTS))):
        ok, msg = run_one(i)
        print(("KILLED   " if ok else "PROBLEM  ") + msg, flush=True)
        survivors += 0 if ok else 1
    print(f"{min(hi, len(MUTANTS)) - lo - survivors} of {min(hi, len(MUTANTS)) - lo} breakages caught")
    return 1 if survivors else 0


if __name__ == "__main__":
    import mutation_tree
    sys.exit(mutation_tree.run(main, __file__))
