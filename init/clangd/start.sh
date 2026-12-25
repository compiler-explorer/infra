#!/bin/bash

set -euo pipefail

SERVICE_CGROUP=$(dirname "${JAIL_CGROUP}")
mkdir -p "${JAIL_CGROUP}"
echo "+cpu +memory +pids" >"${SERVICE_CGROUP}/cgroup.subtree_control"
echo "+cpu +memory +pids" >"${JAIL_CGROUP}/cgroup.subtree_control"

run_jail_open() {
    "${NSJAIL}" --config "${JAIL_CONFIG}" --cgroupv2_mount "${JAIL_CGROUP}" \
        --bindmount_ro "$(dirname "$(dirname "${CLANGD}")")" -- "$@"
}

run_jail() {
    run_jail_open "$@" </dev/null
}

if ! run_jail "${CLANGD}" --version; then
    echo "clangd does not run in its jail" >&2
    exit 1
fi

if run_jail /usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2 --version >/dev/null 2>&1; then
    echo "nsjail ran a program other than clangd: AppArmor is not limiting it" >&2
    exit 1
fi

get_jailed_label() {
    local pid
    for _ in {1..50}; do
        while read -r pid; do
            if [[ "$(cat "/proc/${pid}/comm" 2>/dev/null)" == clangd* ]]; then
                tr -d '\0' <"/proc/${pid}/attr/current"
                return
            fi
        done < <(cat "${JAIL_CGROUP}"/NSJAIL.*/cgroup.procs 2>/dev/null)
        sleep 0.1
    done
}

coproc JAIL { run_jail_open "${CLANGD}" 2>/dev/null; }
jail_input=${JAIL[1]}
label=$(get_jailed_label)
exec {jail_input}>&-
wait "${JAIL_PID}" || true
if [[ "${label}" != *"ce-clangd-jailed"*"(enforce)" ]]; then
    echo "clangd is not confined by AppArmor: its label is '${label}'" >&2
    exit 1
fi
echo "clangd is confined as ${label}"

exec /opt/node/bin/node /opt/ce-clangd/dist/index.js
