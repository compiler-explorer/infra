#!/bin/bash

set -ex

# shellcheck source=start-support.sh
. "${PWD}/start-support.sh"

allow_unprivileged_http_port
setup_cgroups
mount_opt
mount_nosym
restrict_sandbox_sockets
limit_user_keys
disable_io_uring

if ! check_sandbox_preconditions; then
    exit 1
fi

cd "${DEPLOY_DIR}"

exec sudo -u ${CE_USER} -H --preserve-env=NODE_ENV -- \
    env UV_USE_IO_URING=0 \
    HOST=0.0.0.0 \
    PORT=80 \
    METRICS_PORT=10261 \
    CLANGD=/opt/compiler-explorer/clang-23.1.8/bin/clangd \
    JAIL_CGROUP=/sys/fs/cgroup/ce-compile \
    CATALOGUE_URL=https://compiler-explorer.s3.us-east-1.amazonaws.com/public/lsp \
    CATALOGUE_FILE=/home/ce/catalogue.json \
    ALLOWED_ORIGINS='https://godbolt.org,https://*.godbolt.org,https://compiler-explorer.com,https://*.compiler-explorer.com,https://godbo.lt,https://*.godbo.lt' \
    TRUSTED_PROXIES=2 \
    MAX_SESSIONS=30 \
    MAX_SESSIONS_PER_CLIENT=25 \
    /opt/node/bin/node dist/index.js
