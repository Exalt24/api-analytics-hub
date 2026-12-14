FROM ubuntu:24.04

# tgt is the iSCSI target, qemu-io and qemu-img with qemu-block-extra are the initiator
# (libiscsi inside user space, so the container needs no kernel iSCSI module), ansible-core
# configures the target the same way every run.
RUN apt-get update -qq \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
      tgt libiscsi-bin qemu-utils qemu-block-extra python3-venv ca-certificates \
 && python3 -m venv /opt/ansible \
 && /opt/ansible/bin/pip install --quiet ansible-core==2.17.* \
 && rm -rf /var/lib/apt/lists/*

ENV PATH="/opt/ansible/bin:${PATH}"
WORKDIR /lab
COPY ansible /lab/ansible
RUN mkdir -p /srv/lab
CMD ["bash", "/lab/ansible/run_all.sh"]
