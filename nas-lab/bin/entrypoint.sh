#!/bin/bash
# Create the groups, accounts and share folders from access.csv, then run the file server.
set -euo pipefail

CSV=${ACCESS_CSV:-/lab/access.csv}
ROOT=${NAS_ROOT:-/srv/nas}

for g in finance staff it; do
  getent group "$g" >/dev/null || groupadd "$g"
done

mkdir -p "$ROOT"/finance "$ROOT"/shared "$ROOT"/policies "$ROOT"/it /backup
chgrp finance "$ROOT"/finance; chmod 2770 "$ROOT"/finance
chgrp staff   "$ROOT"/shared;  chmod 2770 "$ROOT"/shared
chgrp it      "$ROOT"/policies; chmod 2775 "$ROOT"/policies
chgrp it      "$ROOT"/it;      chmod 2770 "$ROOT"/it

tail -n +2 "$CSV" | while IFS=, read -r user groups status pass; do
  [ -n "$user" ] || continue
  id "$user" >/dev/null 2>&1 || useradd -M -s /usr/sbin/nologin "$user"
  IFS=';' read -ra gs <<<"$groups"
  for g in "${gs[@]}"; do usermod -aG "$g" "$user"; done
  printf '%s\n%s\n' "$pass" "$pass" | smbpasswd -a -s "$user" >/dev/null
  if [ "$status" = "disabled" ]; then smbpasswd -d "$user" >/dev/null; else smbpasswd -e "$user" >/dev/null; fi
done

exec smbd --foreground --no-process-group --debug-stdout
