#!/bin/bash

# Run once on a new admin node, as ubuntu: makes the key the admin node uses to reach every
# other machine and publishes its public half.
#
# The private key is made here and stays here. It used to be fetched from a shared parameter,
# which meant anything able to read that parameter could log in to the whole fleet.

set -euo pipefail

KEY="${HOME}/.ssh/id_ed25519"
PUBLISHED=s3://compiler-explorer/authorized_keys/admin.key

if [[ "$(hostname)" != "admin-node" ]]; then
  echo "This is for the admin node only" >&2
  exit 1
fi

if [[ ! -f "${KEY}" ]]; then
  mkdir -p "${HOME}/.ssh"
  chmod 700 "${HOME}/.ssh"
  ssh-keygen -q -t ed25519 -N '' -C "ce-admin-$(date -u +%Y%m%d)" -f "${KEY}"
fi

aws s3 cp "${KEY}.pub" "${PUBLISHED}" --content-type text/plain

echo "Published:"
ssh-keygen -lf "${KEY}.pub"
cat <<'NOTE'

Linux images copy the authorised keys in when they are built, so machines only trust this key
once their image is rebuilt (or the key is added to them by hand). Windows machines fetch the
keys every boot.
NOTE
