FROM debian:bookworm-slim

# Samba file server, its client for the tests, and rsync for the snapshots
RUN apt-get update \
 && apt-get install -y --no-install-recommends samba samba-vfs-modules smbclient rsync acl procps ca-certificates \
 && rm -rf /var/lib/apt/lists/*

COPY bin/ /lab/bin/
RUN chmod +x /lab/bin/*.sh

ENTRYPOINT ["/lab/bin/entrypoint.sh"]
