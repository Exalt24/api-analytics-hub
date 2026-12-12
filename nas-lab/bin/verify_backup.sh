#!/bin/bash
# The monitoring check: is there a newest snapshot, is it recent enough, and does every file in
# it still match the checksum taken when it was written?
# Exit 0 fine, 1 a problem (the reason is printed), 2 the check could not run.
#   MAX_AGE   seconds the newest snapshot may be (default 90000, a day and an hour)
#   NOW       the clock to judge against, seconds since 1970 (default: now)
set -uo pipefail

DEST=${BACKUP_ROOT:-/backup}
MAX_AGE=${MAX_AGE:-90000}
NOW=${NOW:-$(date -u +%s)}

[ -d "$DEST" ] || { echo "no backup folder $DEST" >&2; exit 2; }
latest=$(ls -1d "$DEST"/2*Z 2>/dev/null | tail -n 1)
if [ -z "$latest" ]; then echo "PROBLEM no snapshot exists"; exit 1; fi

name=$(basename "$latest")
stamp="${name:0:4}-${name:4:2}-${name:6:2} ${name:9:2}:${name:11:2}:${name:13:2}"
taken=$(date -u -d "$stamp" +%s 2>/dev/null) || { echo "cannot read the time in $name" >&2; exit 2; }
age=$(( NOW - taken ))
if [ "$age" -gt "$MAX_AGE" ]; then echo "PROBLEM newest snapshot $name is $age seconds old (limit $MAX_AGE)"; exit 1; fi

[ -f "$latest.manifest" ] || { echo "PROBLEM snapshot $name has no manifest"; exit 1; }
if ! ( cd "$latest" && sha256sum --quiet -c "$latest.manifest" ) >/tmp/verify.out 2>&1; then
  echo "PROBLEM snapshot $name no longer matches its manifest: $(head -n 3 /tmp/verify.out | tr '\n' ' ')"
  exit 1
fi
echo "OK snapshot $name, $age seconds old, $(wc -l < "$latest.manifest") files match"
