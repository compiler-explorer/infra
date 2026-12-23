#!/bin/bash

set -ex

export CE_USER=ce
export PATH=$PATH:/home/ubuntu/node/bin
# Configuration and plugin directory, both root-owned (setup-conan.sh). The data volume holds packages only.
export CONAN_SERVER_HOME=/opt/ce-conan-home
# conanproxy publishes its public pages here (terraform/conan_internal.tf).
export PUBLIC_BUCKET=compiler-explorer-conan-public

cd /home/ubuntu/ceconan/conanproxy
git pull

npm i

# No xtrace while the secrets are in variables: it would log their values.
set +x
CESECRET=$(aws ssm get-parameter --name /compiler-explorer/conanproxysecret | jq -r .Parameter.Value)
CEPASSWORD=$(aws ssm get-parameter --name /compiler-explorer/conanpwd | jq -r .Parameter.Value)
export CESECRET
export CEPASSWORD
# The conan server's configuration is written fresh at every start, into a root-owned directory:
# password from the parameter store, new signing secrets. The service user can read it, not change it.
python3 -I /home/ubuntu/infra/init/sync-conan-server-conf.py "${CONAN_SERVER_HOME}/server.conf"
set -x

# Root-owned venv from setup-conan.sh. No fallback to a copy under the ce user's home: the server
# must not run code that the server's own user can write.
GUNICORN=/opt/ce-conan-venv/bin/gunicorn

# conan_guard wraps the stock conan app (init/conan_guard.py, installed root-owned by setup-conan.sh).
sudo -u ce -H env CONAN_SERVER_HOME="${CONAN_SERVER_HOME}" "${GUNICORN}" -b 127.0.0.1:9300 -w 4 -t 300 \
    --pythonpath /opt/ce-conan-guard conan_guard:app &

# runuser, not sudo: sudo writes the values of --preserve-env variables to the system log.
# It keeps the environment (so the secrets, NODE_ENV and PATH carry over) and sets HOME for the user.
# shellcheck disable=SC2086
#  (we deliberately pass multiple args in ${EXTRA_ARGS}
exec runuser -u ce -- \
    /home/ubuntu/node/bin/node \
    -- index.js \
    ${EXTRA_ARGS}
