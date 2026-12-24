#!/bin/bash

# The admin node's GitHub Actions runner runs this before each job: see ACTIONS_RUNNER_HOOK_JOB_STARTED in
# init-admin-actions-runner.sh. Jobs here can change production, so they have to come from workflows on infra's main
# branch.

ref=${GITHUB_WORKFLOW_REF:-an unknown workflow}

# Everything after the first @, as a branch's name can contain "@refs/heads/main" too.
if [[ $ref == compiler-explorer/infra/.github/workflows/* && ${ref#*@} == refs/heads/main ]]; then
  exit 0
fi

echo "The admin node only runs workflows from the main branch of infra, not $ref"
# Failing isn't enough: GitHub would still run the job's "if: always()" steps. So stop the process that runs the job,
# which is this script's parent. The runner then reports the job as failed and waits for the next one.
kill -KILL "$PPID"
exit 1
