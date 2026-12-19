#!/bin/bash

set -ex

export CE_USER=ce
export PATH=$PATH:/home/ubuntu/node/bin

cd /home/ubuntu/ceconan/conanproxy
git pull

npm i

# No xtrace while the secrets are in variables: it would log their values.
set +x
CESECRET=$(aws ssm get-parameter --name /compiler-explorer/conanproxysecret | jq -r .Parameter.Value)
CEPASSWORD=$(aws ssm get-parameter --name /compiler-explorer/conanpwd | jq -r .Parameter.Value)
export CESECRET
export CEPASSWORD
# The conan server's own login and signing secrets live in server.conf on the data volume, which outlives
# the instance. Bring its password in line with the parameter store, and renew the signing secrets, at every start.
# -I keeps python from loading anything out of the ce user's home (user site-packages, PYTHON* variables).
runuser -u "${CE_USER}" -- python3 -I /home/ubuntu/infra/init/sync-conan-server-conf.py "/home/${CE_USER}/.conan_server/server.conf"
set -x

# Root-owned venv from setup-conan.sh. No fallback to a copy under the ce user's home: the server
# must not run code that the server's own user can write.
GUNICORN=/opt/ce-conan-venv/bin/gunicorn

sudo -u ce -H "${GUNICORN}" -b 127.0.0.1:9300 -w 4 -t 300 conans.server.server_launcher:app &

# runuser, not sudo: sudo writes the values of --preserve-env variables to the system log.
# It keeps the environment (so the secrets, NODE_ENV and PATH carry over) and sets HOME for the user.
# shellcheck disable=SC2086
#  (we deliberately pass multiple args in ${EXTRA_ARGS}
exec runuser -u ce -- \
    /home/ubuntu/node/bin/node \
    -- index.js \
    ${EXTRA_ARGS}
