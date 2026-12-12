#!/bin/bash
# Put a file or folder back from a snapshot, or the whole tree after a loss.
#   restore.sh <snapshot|latest> <path inside the share tree, or . for everything>
# The snapshot's files are checked against its manifest BEFORE anything is written, so a damaged
# snapshot can never overwrite good live data (the first version copied first and checked after,
# and a damaged copy replaced the good file). The restored copy keeps its owner, group and mode,
# and is checked again once it is in place.
set -euo pipefail

DEST=${BACKUP_ROOT:-/backup}
SRC=${NAS_ROOT:-/srv/nas}
snap=${1:?snapshot name or latest}
rel=${2:?path to restore, or . for all}

if [ "$snap" = latest ]; then snap=$(basename "$(ls -1d "$DEST"/2*Z | tail -n 1)"); fi
[ -d "$DEST/$snap" ] || { echo "no snapshot $snap" >&2; exit 2; }
[ -f "$DEST/$snap.manifest" ] || { echo "snapshot $snap has no manifest" >&2; exit 2; }
case "$rel" in /*|*..*) echo "path must stay inside the share tree" >&2; exit 2;; esac
if [ "$rel" != . ] && [ ! -e "$DEST/$snap/$rel" ]; then echo "$rel is not in snapshot $snap" >&2; exit 2; fi

# the manifest lines that belong to what is being restored
wanted=$(mktemp)
if [ "$rel" = . ]; then
  cp "$DEST/$snap.manifest" "$wanted"
else
  awk -v r="./$rel" '{ f=$0; sub(/^[0-9a-f]+  /,"",f); if (f == r || index(f, r "/") == 1) print }' "$DEST/$snap.manifest" > "$wanted"
fi

# 1. the snapshot itself must still match, before it is allowed to touch live data
if ! ( cd "$DEST/$snap" && sha256sum --quiet -c "$wanted" ) >/tmp/restore-check.out 2>&1; then
  grep -E 'FAILED' /tmp/restore-check.out | sed 's/^/MISMATCH /' >&2 || true
  echo "snapshot $snap is damaged, nothing was restored" >&2
  rm -f "$wanted"
  exit 1
fi

# 2. copy it back
mkdir -p "$SRC"
if [ "$rel" = . ]; then
  rsync -aHAX "$DEST/$snap"/ "$SRC"/
else
  mkdir -p "$SRC/$(dirname "$rel")"
  rsync -aHAX "$DEST/$snap/$rel" "$SRC/$(dirname "$rel")/"
fi

# 3. and check what is now in place
if ! ( cd "$SRC" && sha256sum --quiet -c "$wanted" ) >/tmp/restore-check.out 2>&1; then
  grep -E 'FAILED' /tmp/restore-check.out | sed 's/^/MISMATCH /' >&2 || true
  rm -f "$wanted"
  exit 1
fi
rm -f "$wanted"
echo "restored $rel from $snap, checksums match"
