#!/bin/bash
# An off site copy of a snapshot in an S3 compatible bucket (a second container), so the
# backup does not live only on the file server's own disk.
#   offsite.sh push [snapshot|latest]    send the snapshot and its manifest, read the copy back and compare
#   offsite.sh verify [snapshot|latest]  read the copy in the bucket again and compare it with the checksum stored beside it
#   offsite.sh pull [snapshot|latest]    bring a snapshot back from the bucket into the backup folder
#   offsite.sh rclone <args>             rclone with the bucket already configured (used by the tests)
# The snapshot travels as one tar archive so owner, group, mode and ACLs survive the trip, and a
# pulled snapshot is checked against its manifest before it is kept, like a restore is.
# Exit 0 fine, 1 a problem is named, 2 the command could not run, 3 the snapshot already exists locally.
set -euo pipefail

DEST=${BACKUP_ROOT:-/backup}
BUCKET=${OFFSITE_BUCKET:-naslab-offsite}
export RCLONE_CONFIG_OFFSITE_TYPE=s3
export RCLONE_CONFIG_OFFSITE_PROVIDER=Other
export RCLONE_CONFIG_OFFSITE_ENDPOINT=${OFFSITE_ENDPOINT:-http://objectstore:5000}
export RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID=${OFFSITE_KEY:-labkey}
export RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY=${OFFSITE_SECRET:-labsecret-change-me}
RC="rclone --retries 1 --low-level-retries 2"

cmd=${1:?push, verify, pull or rclone}
if [ "$cmd" = rclone ]; then shift; exec rclone "$@"; fi
snap=${2:-latest}

# the object store may still be starting when the first command arrives
for _ in $(seq 1 30); do $RC lsd offsite: >/dev/null 2>&1 && break; sleep 1; done
$RC lsd offsite: >/dev/null 2>&1 || { echo "the object store at $RCLONE_CONFIG_OFFSITE_ENDPOINT does not answer" >&2; exit 2; }

local_latest() { basename "$(ls -1d "$DEST"/2*Z 2>/dev/null | tail -n 1)"; }
remote_latest() { $RC lsf "offsite:$BUCKET" --include '2*Z.tar' 2>/dev/null | sort | tail -n 1 | sed 's/\.tar$//'; }

case "$cmd" in
push)
  [ "$snap" = latest ] && snap=$(local_latest)
  [ -n "$snap" ] && [ -d "$DEST/$snap" ] || { echo "no snapshot $snap" >&2; exit 2; }
  [ -f "$DEST/$snap.manifest" ] || { echo "snapshot $snap has no manifest" >&2; exit 2; }
  tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
  tar -C "$DEST/$snap" --acls --xattrs --numeric-owner -cf "$tmp/$snap.tar" .
  want=$(sha256sum < "$tmp/$snap.tar" | cut -d' ' -f1)
  echo "$want" > "$tmp/$snap.tar.sha256"
  $RC mkdir "offsite:$BUCKET"
  $RC copyto "$tmp/$snap.tar" "offsite:$BUCKET/$snap.tar"
  $RC copyto "$DEST/$snap.manifest" "offsite:$BUCKET/$snap.manifest"
  $RC copyto "$tmp/$snap.tar.sha256" "offsite:$BUCKET/$snap.tar.sha256"
  got=$($RC cat "offsite:$BUCKET/$snap.tar" | sha256sum | cut -d' ' -f1)
  if [ "$want" != "$got" ]; then echo "PROBLEM the copy of $snap in the bucket does not match what was sent"; exit 1; fi
  echo "OK snapshot $snap copied off site ($want)"
  ;;
verify)
  [ "$snap" = latest ] && snap=$(remote_latest)
  [ -n "$snap" ] || { echo "PROBLEM the bucket holds no snapshot"; exit 1; }
  want=$($RC cat "offsite:$BUCKET/$snap.tar.sha256" 2>/dev/null | tr -d '[:space:]') || want=""
  [ -n "$want" ] || { echo "PROBLEM snapshot $snap has no checksum in the bucket"; exit 1; }
  got=$($RC cat "offsite:$BUCKET/$snap.tar" 2>/dev/null | sha256sum | cut -d' ' -f1)
  if [ "$want" != "$got" ]; then echo "PROBLEM the copy of $snap in the bucket no longer matches its checksum"; exit 1; fi
  echo "OK snapshot $snap in the bucket matches its checksum"
  ;;
pull)
  [ "$snap" = latest ] && snap=$(remote_latest)
  [ -n "$snap" ] || { echo "the bucket holds no snapshot" >&2; exit 2; }
  if [ -e "$DEST/$snap" ]; then echo "snapshot $snap already exists here" >&2; exit 3; fi
  rm -rf "$DEST/$snap.partial" "$DEST/$snap.manifest.partial"
  mkdir -p "$DEST/$snap.partial"
  $RC cat "offsite:$BUCKET/$snap.tar" | tar -C "$DEST/$snap.partial" --acls --xattrs --numeric-owner -xf -
  $RC copyto "offsite:$BUCKET/$snap.manifest" "$DEST/$snap.manifest.partial"
  if ! ( cd "$DEST/$snap.partial" && sha256sum --quiet -c "$DEST/$snap.manifest.partial" ) >/tmp/pull-check.out 2>&1; then
    grep -E 'FAILED' /tmp/pull-check.out | sed 's/^/MISMATCH /' >&2 || true
    rm -rf "$DEST/$snap.partial" "$DEST/$snap.manifest.partial"
    echo "the copy of $snap in the bucket is damaged, nothing was kept" >&2
    exit 1
  fi
  mv "$DEST/$snap.manifest.partial" "$DEST/$snap.manifest"
  mv "$DEST/$snap.partial" "$DEST/$snap"
  echo "snapshot $snap brought back from the bucket, checksums match"
  ;;
*)
  echo "usage: offsite.sh push|verify|pull [snapshot|latest]" >&2; exit 2 ;;
esac
