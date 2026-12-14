#!/usr/bin/env bash
# Runs the setup twice (the second run must report changed=0) and then the drill.
set -euo pipefail
cd /lab/ansible
export ANSIBLE_NOCOLOR=1 ANSIBLE_LOCALHOST_WARNING=False ANSIBLE_INVENTORY_UNPARSED_WARNING=False

echo "== setup, first run =="
ansible-playbook -i localhost, site.yml | tee /tmp/first.txt | tail -n 12
echo "== setup, second run (must change nothing) =="
ansible-playbook -i localhost, site.yml | tee /tmp/second.txt | tail -n 12
second_changed=$(grep -E '^localhost +:' /tmp/second.txt | sed -E 's/.*changed=([0-9]+).*/\1/')
echo "second run changed=${second_changed}"
if [ "${second_changed}" != "0" ]; then echo "FAIL: setup is not idempotent"; exit 1; fi

echo "== drill =="
ansible-playbook -i localhost, verify.yml | tee /tmp/drill.txt | tail -n 30
grep -E '^localhost +:' /tmp/drill.txt
echo "== target as seen by tgtadm =="
tgtadm --lld iscsi --op show --mode target | grep -E 'Target [0-9]|Backing store path|Size:|ACL|127.0.0.1'
