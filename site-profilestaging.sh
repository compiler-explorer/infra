#!/usr/bin/env bash
# Sourced when running in profilestaging mode
export BRANCH=profilestaging
export NODE_ENV=production
export CE_PROP_ENV="${CE_PROP_ENV} --env ${BRANCH} --debug"

# shellcheck source=site-profile-common.sh
source "$(dirname "${BASH_SOURCE[0]}")/site-profile-common.sh"
