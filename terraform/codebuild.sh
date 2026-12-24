#!/bin/bash
# Run by the ce-terraform CodeBuild project (codebuild.tf). Plans main, or applies the saved plan named by PLAN_ID.
set -euo pipefail

MAX_AGE_SECONDS=3600

# Shows a noisy command's output only if it fails.
quietly() {
    "$@" >/tmp/quiet.log 2>&1 || {
        cat /tmp/quiet.log
        return 1
    }
}

plan() {
    local id status=0
    id="$(date +%s)-$(git rev-parse HEAD)"
    git log -1 --format='Planning %h: %s'
    # The plan pins the version of each Lambda package. Building them needs uv.
    quietly make "$PWD/.uv/uv" upload-lambda upload-events-lambda
    quietly terraform -chdir=terraform init -input=false -lockfile=readonly
    terraform -chdir=terraform plan -no-color -input=false -lock-timeout=60s -detailed-exitcode -out=/tmp/plan || status=$?
    case "$status" in
    0) echo "Nothing to apply." ;;
    2)
        quietly aws s3 cp /tmp/plan "s3://${PLANS_BUCKET}/${id}"
        echo "To apply exactly this within an hour: ce terraform apply ${id}"
        ;;
    *) return "$status" ;;
    esac
}

apply() {
    local id=$1 age
    [[ "$id" =~ ^([0-9]{10})-([0-9a-f]{40})$ ]] || {
        # Not showing it: a build can be started with a secret's value here.
        echo "That isn't a plan id"
        return 1
    }
    local planned_at=${BASH_REMATCH[1]} commit=${BASH_REMATCH[2]}
    age=$(($(date +%s) - planned_at))
    # Terraform refuses a plan if the state has changed since, but doesn't notice changes made by hand.
    if ((age > MAX_AGE_SECONDS)); then
        echo "This plan is over an hour old. Make a new one with: ce terraform plan"
        return 1
    fi
    quietly aws s3 cp "s3://${PLANS_BUCKET}/${id}" /tmp/plan
    quietly git checkout --detach "$commit"
    git log -1 --format='Applying %h: %s'
    quietly terraform -chdir=terraform init -input=false -lockfile=readonly
    terraform -chdir=terraform apply -no-color -input=false -lock-timeout=60s /tmp/plan
}

# In a function, so that bash has read this whole file before apply checks out another version of it.
main() {
    # `ce terraform` waits for this line, as the end of a log can arrive after the build has finished.
    trap 'echo "[end of ce-terraform output]"' EXIT
    cd "$(dirname "$0")/.."
    if [[ -n "${PLAN_ID:-}" ]]; then
        apply "$PLAN_ID"
    else
        plan
    fi
    exit
}

main
