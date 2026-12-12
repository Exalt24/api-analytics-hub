#!/bin/bash
# Who can open and who can change each share, worked out from the live Samba configuration and
# the live group membership, with each account's state. The output is CSV so it can be kept as
# the record of access and compared from one review to the next.
set -euo pipefail

echo "share,user,access,account"
state() { pdbedit -L -v -u "$1" 2>/dev/null | awk -F': *' '/Account Flags/ {print ($2 ~ /D/) ? "disabled" : "active"}'; }

testparm -s 2>/dev/null | awk '
  /^\[/ { share=substr($0,2,length($0)-2); next }
  share != "" && share != "global" && /valid users/ { sub(/^[^=]*= */,""); valid[share]=$0 }
  share != "" && share != "global" && /write list/  { sub(/^[^=]*= */,""); write[share]=$0 }
  END { for (s in valid) print s "|" valid[s] "|" write[s] }
' | sort | while IFS='|' read -r share valid write; do
  members() { # expand "@group other" into user names
    for tok in $1; do
      case "$tok" in
        @*) getent group "${tok#@}" | cut -d: -f4 | tr ',' ' ' ;;
        *) echo "$tok" ;;
      esac
    done | tr ' ' '\n' | sort -u
  }
  for u in $(members "$valid"); do
    if echo " $(members "$write" | tr '\n' ' ') " | grep -q " $u "; then acc=change; else acc=read; fi
    echo "$share,$u,$acc,$(state "$u")"
  done
done
