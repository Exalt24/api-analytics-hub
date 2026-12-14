#!/usr/bin/env bash
# Breaks the lab on purpose, one rule at a time, and checks that the drill turns red.
# A mutant that still passes means the drill does not check that rule.
set -uo pipefail
export ANSIBLE_NOCOLOR=1 ANSIBLE_LOCALHOST_WARNING=False ANSIBLE_INVENTORY_UNPARSED_WARNING=False
cd /lab/ansible

reset_lab() {
  pkill -9 -x tgtd 2>/dev/null || true
  for _ in $(seq 1 20); do pgrep -x tgtd >/dev/null || break; sleep 0.5; done
  if pgrep -x tgtd >/dev/null; then echo "tgtd would not stop"; exit 2; fi
  rm -rf /srv/lab/* /tmp/m
  mkdir -p /tmp/m
  cp site.yml verify.yml /tmp/m/
}

run_pair() {
  ( cd /tmp/m && ansible-playbook -i localhost, site.yml >/tmp/m/site.log 2>&1 && ansible-playbook -i localhost, verify.yml >/tmp/m/verify.log 2>&1 )
}

caught=0
total=0
check() {  # name, sed expression, file
  total=$((total + 1))
  reset_lab
  sed -i -E "$2" "/tmp/m/$3"
  if cmp -s "$3" "/tmp/m/$3"; then echo "MUTANT-NOT-APPLIED $1"; return; fi
  if run_pair; then echo "SURVIVED  $1"; else caught=$((caught + 1)); echo "CAUGHT    $1"; fi
}

reset_lab; run_pair && echo "BASELINE passes" || { echo "BASELINE FAILS"; exit 1; }

# \x27 is a single quote: the commands sit inside double quoted YAML strings.
check "replication step skipped"                     's#^(\s+ansible.builtin.command: )"qemu-img convert .*"#\1"true"#' verify.yml
check "test writes to the replica, not the overlay"  's#qemu-io -f qcow2 -c \x27write -P 0xee 0 1M\x27 \{\{ work \}\}/test-overlay.qcow2#qemu-io -f raw -c \x27write -P 0xee 0 1M\x27 {{ replica }}#' verify.yml
check "ACL allows another address only"              's#initiator_address: 127.0.0.1#initiator_address: 10.9.9.9#' site.yml
check "replica LUN is smaller than production"       's#(replica.img, size: )32M#\116M#' site.yml
check "production pattern is never written"          's#-c \x27write -P 0x5a 0 4M\x27 -c \x27write -P 0xc3 8M 4M\x27#-c \x27write -P 0x00 0 4M\x27#' verify.yml
check "live failover writes to production"           's#qemu-io -f raw -c \x27write -P 0x77 0 1M\x27 \{\{ replica \}\}#qemu-io -f raw -c \x27write -P 0x77 0 1M\x27 {{ prod }}#' verify.yml

echo "caught ${caught} of ${total}"
[ "${caught}" = "${total}" ]
