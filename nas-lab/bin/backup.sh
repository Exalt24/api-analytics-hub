#!/bin/bash
# A dated snapshot of the whole share tree. Unchanged files are hard links to the previous
# snapshot, so a day with no changes costs almost nothing. The snapshot is written under a
# .partial name and renamed only when the copy and its checksum manifest are complete, so a
# half finished run is never mistaken for a backup.
#   SNAP_TS   name of the snapshot (default: now, UTC)
#   KEEP      how many snapshots to keep (default 7)
set -euo pipefail

SRC=${NAS_ROOT:-/srv/nas}
DEST=${BACKUP_ROOT:-/backup}
KEEP=${KEEP:-7}
TS=${SNAP_TS:-$(date -u +%Y%m%dT%H%M%SZ)}

mkdir -p "$DEST"
prev=$(ls -1d "$DEST"/2*Z 2>/dev/null | tail -n 1 || true)
if [ -e "$DEST/$TS" ]; then echo "snapshot $TS already exists" >&2; exit 3; fi

rm -rf "$DEST/$TS.partial"
# --modify-window=-1 compares modification times exactly: by default rsync rounds them to the
# second, so a file rewritten with the same size inside one second was treated as unchanged and
# linked to the old copy (the first test run found this).
rsync -aHAX --delete --modify-window=-1 ${prev:+--link-dest="$prev"} "$SRC"/ "$DEST/$TS.partial"/
( cd "$DEST/$TS.partial" && find . -type f -print0 | sort -z | xargs -0 -r sha256sum ) > "$DEST/$TS.manifest.partial"
mv "$DEST/$TS.manifest.partial" "$DEST/$TS.manifest"
mv "$DEST/$TS.partial" "$DEST/$TS"

# keep the newest $KEEP snapshots
ls -1d "$DEST"/2*Z 2>/dev/null | head -n "-$KEEP" | while read -r old; do
  rm -rf "$old" "$old.manifest"
done
echo "snapshot $TS written ($(wc -l < "$DEST/$TS.manifest") files)"
