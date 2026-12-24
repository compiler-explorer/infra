#!/bin/bash

# The admin node's GitHub Actions runner runs this before each job, and fails the job if this fails: see
# ACTIONS_RUNNER_HOOK_JOB_STARTED in init-admin-actions-runner.sh. Jobs here can change production, so they have to come
# from workflows on infra's main branch.

set -euo pipefail

case "${GITHUB_WORKFLOW_REF:-}" in
  compiler-explorer/infra/.github/workflows/*@refs/heads/main) ;;
  *)
    echo "The admin node only runs workflows from the main branch of infra, not ${GITHUB_WORKFLOW_REF:-an unknown one}"
    exit 1
    ;;
esac
