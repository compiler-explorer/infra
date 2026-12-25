#!/bin/bash

set -uo pipefail

INFRA="${INFRA:-/infra}"
CONF="${INFRA}/init/clangd"
failed=0

fail() {
    echo "Host check failed: $1" >&2
    failed=1
}

first_unprotected_path() {
    local offender
    offender=$(find -H "$1" \( ! -user root -o \( ! -type l -perm /022 \) \) -print -quit) || offender="$1"
    echo "${offender}"
}

for path in /infra/.deploy /etc/systemd/system/compiler-explorer.service /lib/systemd/system/compiler-explorer.service /opt/ce-clangd/app.js; do
    [[ ! -e "${path}" ]] || fail "${path} exists: clangd must never share a machine with Compiler Explorer"
done

for path in /usr/local/bin/nsjail /opt/node /opt/ce-clangd /etc/ce-clangd.env /etc/nftables.conf \
    /etc/apparmor.d/usr.local.bin.nsjail /etc/auto.master.d/cefs.autofs /etc/auto.cefs /etc/auto.cefs.sub "${CONF}"; do
    if [[ ! -e "${path}" ]]; then
        fail "${path} is missing"
        continue
    fi
    offender=$(first_unprotected_path "${path}")
    [[ -z "${offender}" ]] || fail "${offender} is not root-owned or is writable by others"
done

cmp -s "${CONF}/nsjail.apparmor" /etc/apparmor.d/usr.local.bin.nsjail || fail "the AppArmor profile is not ours"
cmp -s "${CONF}/nftables.conf" /etc/nftables.conf || fail "the firewall rules are not ours"
cmp -s "${INFRA}/init/auto.cefs.sub" /etc/auto.cefs.sub || fail "/etc/auto.cefs.sub is not ours"

for profile in /usr/local/bin/nsjail ce-clangd-jailed; do
    grep -qxF "${profile} (enforce)" /sys/kernel/security/apparmor/profiles || fail "AppArmor does not enforce ${profile}"
done

nft list chain inet ce_clangd service 2>/dev/null | grep -q reject || fail "the firewall is not loaded"

while IFS='=' read -r key value; do
    actual=$(sysctl -n "${key// /}" 2>/dev/null)
    [[ "${actual}" == "${value// /}" ]] || fail "${key// /} is '${actual}', not '${value// /}'"
done <"${CONF}/sysctl.conf"

grep -q '^tls ' /proc/modules && fail "the tls kernel module is loaded"
[[ "$(modprobe --show-depends tls 2>/dev/null | tail -n 1)" == 'install /bin/false'* ]] ||
    fail "the tls kernel module can be loaded"

for target in /efs /opt/compiler-explorer; do
    options=",$(findmnt -n -o VFS-OPTIONS --mountpoint "${target}" | tail -n 1),"
    for option in ro nosuid nodev; do
        [[ "${options}" == *",${option},"* ]] || fail "${target} is not mounted ${option}"
    done
done

[[ -z "$(swapon --noheadings --show)" ]] || fail "swap is on"

exit "${failed}"
