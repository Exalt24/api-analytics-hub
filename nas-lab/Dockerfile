FROM debian:bookworm-slim

# Samba file server, its client for the tests, rsync for the snapshots, rclone for the off site copy
RUN apt-get update \
 && apt-get install -y --no-install-recommends samba samba-vfs-modules smbclient rsync acl procps ca-certificates rclone \
 && rm -rf /var/lib/apt/lists/*

COPY bin/ /lab/bin/
RUN chmod +x /lab/bin/*.sh

ENTRYPOINT ["/lab/bin/entrypoint.sh"]
