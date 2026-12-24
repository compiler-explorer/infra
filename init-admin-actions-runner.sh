#!/bin/bash

# Run once on a new admin node, as ubuntu: registers it with GitHub as the organisation's
# "admin" runner and starts it as a service.
#
# Needs a registration token (valid for an hour) from
#   https://github.com/organizations/compiler-explorer/settings/actions/runners/new
# or
#   gh api -X POST orgs/compiler-explorer/actions/runners/registration-token --jq .token
# Pass it as RUNNER_TOKEN or type it at the prompt; it is not taken as an argument so that it
# stays out of the shell history and the process list.

set -euo pipefail

RUNNER_DIR="${HOME}/actions-runner"
INFRA_DIR="${HOME}/infra"

if [[ "$(hostname)" != "admin-node" ]]; then
  echo "This is for the admin node only" >&2
  exit 1
fi
if [[ -f "${RUNNER_DIR}/.runner" ]]; then
  echo "Already registered; remove it first with: cd ${RUNNER_DIR} && ./config.sh remove" >&2
  exit 1
fi
if [[ -z "${RUNNER_TOKEN:-}" ]]; then
  read -rsp "Registration token: " RUNNER_TOKEN
  echo
fi

cd "${RUNNER_DIR}"

# The runner records LANG at registration time and uses it for every job.
LANG=C.UTF-8 ./config.sh --unattended \
  --url https://github.com/compiler-explorer \
  --token "${RUNNER_TOKEN}" \
  --name admin-node \
  --runnergroup Admin \
  --labels admin \
  --work _work \
  --replace

# Jobs run `ce`, which lives in the infra checkout. The runner would otherwise record whatever
# PATH this shell happens to have.
echo "${INFRA_DIR}/.venv/bin:${INFRA_DIR}/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin" >.path

# Refuse jobs that aren't from infra's main branch.
echo "ACTIONS_RUNNER_HOOK_JOB_STARTED=${INFRA_DIR}/admin/check-runner-job.sh" >>.env

sudo ./svc.sh install ubuntu
sudo ./svc.sh start
sudo ./svc.sh status
