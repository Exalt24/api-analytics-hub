#!/bin/bash
# Someone leaves: switch the account off, take it out of every group, and hand the files it
# owns to a named person, so no business data stays owned by a closed account.
#   offboard.sh <leaver> <heir>
# The change is also written to /lab/offboarding.log so there is a record of who did what.
set -euo pipefail

leaver=${1:?leaver}
heir=${2:?heir}
ROOT=${NAS_ROOT:-/srv/nas}

id "$leaver" >/dev/null 2>&1 || { echo "no such account $leaver" >&2; exit 2; }
id "$heir" >/dev/null 2>&1 || { echo "no such heir $heir" >&2; exit 2; }
# HOME-PATH-OK: both names are script arguments for two lab accounts, not the machine's login name
[ "$leaver" != "$heir" ] || { echo "the heir must be someone else" >&2; exit 2; }

smbpasswd -d "$leaver" >/dev/null
for g in $(id -nG "$leaver"); do
  # HOME-PATH-OK: skips the account's own private group, not a role decided by a name
  [ "$g" = "$leaver" ] && continue
  gpasswd -d "$leaver" "$g" >/dev/null
done
moved=$(find "$ROOT" -user "$leaver" | wc -l)
find "$ROOT" -user "$leaver" -exec chown -h "$heir" {} +
echo "$(date -u +%FT%TZ) offboarded $leaver, $moved items now owned by $heir" | tee -a /lab/offboarding.log
