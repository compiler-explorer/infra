#!/bin/bash

set -exuo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

export APP_JOB=ce_lsp
export APP_PORT=10261

bash "${DIR}/setup-node.sh"

systemctl disable compiler-explorer
rm /lib/systemd/system/compiler-explorer.service

mkdir /infra/.deploy
tar --no-same-owner --strip-components=1 -xzf /tmp/ce-lsp.tar.gz -C /infra/.deploy
chmod -R u=rwX,go=rX /infra/.deploy
rm /tmp/ce-lsp.tar.gz

cp /infra/init/ce-lsp.service /lib/systemd/system/ce-lsp.service
systemctl daemon-reload
systemctl enable ce-lsp
