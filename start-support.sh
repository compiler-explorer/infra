#!/bin/bash

# designed to be sourced

CE_USER=ce

METADATA_TOKEN=$(curl -s -X PUT "http://169.254.169.254/latest/api/token" -H "X-aws-ec2-metadata-token-ttl-seconds: 21600")
ENV=$(curl -s -H "X-aws-ec2-metadata-token: $METADATA_TOKEN" http://169.254.169.254/latest/meta-data/tags/instance/Environment)
if [ -z "${ENV}" ]; then
    echo "Environment not set!!"
    exit 1
fi
echo Running in environment "${ENV}"

DEPLOY_DIR=${PWD}/.deploy
COMPILERS_FILE=$DEPLOY_DIR/discovered-compilers.json

# shellcheck disable=SC1090
source "${PWD}/site-${ENV}.sh"

get_conf() {
    aws ssm get-parameter --name "$1" | jq -r .Parameter.Value
}

mount_opt() {
    mkdir -p /opt/compiler-explorer
    mountpoint /opt/compiler-explorer || mount --bind /efs/compiler-explorer /opt/compiler-explorer

    mkdir -p /opt/intel
    mountpoint /opt/intel || mount --bind /efs/intel /opt/intel

    mkdir -p /opt/arm
    mountpoint /opt/arm || mount --bind /efs/arm /opt/arm

    mkdir -p /opt/qnx
    mountpoint /opt/qnx || mount --bind /efs/qnx /opt/qnx

    [ -f /opt/.health ] || touch /opt/.health
    mountpoint /opt/.health || mount --bind /efs/.health /opt/.health
}

get_discovered_compilers() {
    local DEST=$1
    local S3_FILE=$2
    S3_FILE=$(echo "${S3_FILE}" | sed -e 's/.*\/\d*/gh-/g' -e 's/.tar.xz/.json/g')
    local URL=https://s3.amazonaws.com/compiler-explorer/dist/discovery/${BRANCH}/${S3_FILE}
    echo "Discovered compilers from ${URL}"
    curl -sf -o "${COMPILERS_FILE}" "${URL}" || true
}

get_released_code() {
    local DEST=$1
    local S3_KEY=$2
    local URL=https://s3.amazonaws.com/compiler-explorer/${S3_KEY}
    echo "Unpacking build from ${URL}"
    mkdir -p "${DEST}"
    pushd "${DEST}"
    echo "${S3_KEY}" >s3_key
    curl -sL "${URL}" | tar Jxf -
    popd
}

# The service user, and so every jail, only needs to read the release.
lock_down_deploy_dir() {
    chown -R root:root "${DEPLOY_DIR}"
    chmod -R u=rwX,go=rX "${DEPLOY_DIR}"
}

# Prints the first file under $1 (following $1 itself if it is a link) that is not root-owned or is
# writable by group or others. If the tree cannot be fully inspected, prints $1 itself.
first_unprotected_path() {
    local offender
    offender=$(find -H "$1" \( ! -user root -o \( ! -type l -perm /022 \) \) -print -quit) || offender="$1"
    echo "${offender}"
}

update_code() {
    local S3_KEY
    local CUR_S3_KEY=""
    echo "Check to see if CE code needs updating"
    S3_KEY=$(curl -sL "https://s3.amazonaws.com/compiler-explorer/version/${BRANCH}")
    if [[ -f "${DEPLOY_DIR}/s3_key" ]]; then
        CUR_S3_KEY=$(cat "${DEPLOY_DIR}/s3_key")
    fi

    # A tree the service user could have written to is not trusted, even if it is the right build.
    if [[ "${S3_KEY}" == "${CUR_S3_KEY}" && -z "$(first_unprotected_path "${DEPLOY_DIR}")" ]]; then
        echo "Build ${S3_KEY} already checked out"
    else
        rm -rf "${DEPLOY_DIR}"
        get_released_code "${DEPLOY_DIR}" "${S3_KEY}"
        get_discovered_compilers "${DEPLOY_DIR}" "${S3_KEY}"
        lock_down_deploy_dir
    fi
}

# TEMPORARY, until the node kernel is patched: allow nsjail and everything it runs to create only
# unix and netlink sockets, replacing the permissive profile setup-node.sh installs. This breaks user programs that use sockets, even locally;
# remove this function (and iface_no_lo in the CE nsjail configs) once the kernel is fixed.
#
# nsjail opens an IPv4 socket itself to bring loopback up, so the profile is only loaded when
# the deployed CE build tells nsjail not to (iface_no_lo). An older build keeps the old profile.
# Loaded here rather than baked into the image so the image works with either kind of build.
restrict_sandbox_sockets() {
    local cfg
    for cfg in "${DEPLOY_DIR}/etc/nsjail/compilers-and-tools.cfg" "${DEPLOY_DIR}/etc/nsjail/user-execution.cfg"; do
        if ! grep -q '^iface_no_lo: true' "${cfg}"; then
            echo "WARNING: ${cfg} lacks iface_no_lo; NOT restricting sandbox sockets"
            return 0
        fi
    done
    local profile=/etc/apparmor.d/usr.local.bin.nsjail
    local new=/run/ce-nsjail-profile
    cat >"${new}" <<'PROFILE'
abi <abi/4.0>,
include <tunables/global>

/usr/local/bin/nsjail flags=(attach_disconnected,mediate_deleted) {
  # No net_admin: keeps jailed code away from the netlink configuration surface (tc, xfrm,
  # nftables, link changes) inside nested user namespaces. TEMPORARY like the rest of this.
  capability chown dac_override dac_read_search fowner fsetid kill setgid setuid setpcap sys_chroot
             sys_admin sys_ptrace sys_resource sys_nice mknod ipc_lock ipc_owner lease setfcap audit_write,
  # Nothing a compile node runs in a jail mounts an overlay. TEMPORARY like the rest of this.
  audit deny mount fstype=overlay,
  mount, remount, umount, pivot_root, ptrace, signal, unix, userns, mqueue, io_uring, dbus,
  /{,**} rwlkm,
  # Everything nsjail runs keeps this profile and gains ce-jailed on top (a stack: both must
  # allow an operation). It has to be this spelling: the jail sets no_new_privs, under which
  # only a stacking transition is permitted, and "px -> &name" or a child profile with cx
  # makes every exec in every jail fail.
  allow pix /** -> &ce-jailed,
  # Socket families are an allow-list: other families (smc, rds, ...) can wrap TCP sockets too.
  network unix,
  network netlink,
  audit deny network inet,
  audit deny network inet6,
}

# Stacked onto every program in a jail. It allows everything the profile above does except
# creating user namespaces: nsjail makes the one the jail needs before it runs anything, and
# nothing we run inside a jail needs another. The limits themselves stay in the profile above.
profile ce-jailed flags=(attach_disconnected,mediate_deleted) {
  capability,
  network,
  mount, remount, umount, pivot_root, ptrace, signal, unix, mqueue, io_uring, dbus,
  /{,**} rwlkm,
  /** ix,
  audit deny userns,
}
PROFILE
    # An image whose AppArmor cannot take this profile keeps the old one rather than failing to start.
    if ! apparmor_parser -Q "${new}"; then
        echo "WARNING: restrictive nsjail profile does not parse; NOT restricting sandbox sockets"
        rm -f "${new}"
        return 0
    fi
    mv "${new}" "${profile}"
    apparmor_parser -r "${profile}"
    echo "Sandbox sockets restricted to unix and netlink by AppArmor"
}

# TEMPORARY, like restrict_sandbox_sockets: nothing a compile node runs as a non-root user needs
# kernel keys, so give non-root users no quota for them. The kernel refuses 0; a one-byte quota is
# smaller than any key. Root's quota is separate and unchanged. Remove with the socket restriction.
limit_user_keys() {
    sysctl -q -w kernel.keys.maxkeys=1 kernel.keys.maxbytes=1 ||
        echo "WARNING: could not limit kernel key quotas"
}

# Turn io_uring off for every process on the node. Unlike the restrictions above this is not tied
# to a particular kernel fix: it is a standing reduction of what user code can reach in the kernel,
# made speculatively. The cost is that user programs using io_uring (we offer liburing as a
# library) get EPERM from io_uring_setup. The site itself already runs with UV_USE_IO_URING=0.
# Revisit if that cost turns out to matter to people.
disable_io_uring() {
    sysctl -q -w kernel.io_uring_disabled=2 ||
        echo "WARNING: could not disable io_uring"
}

install_asmparser() {
    rm -f /usr/local/bin/asm-parser
    cp /opt/compiler-explorer/asm-parser/asm-parser /usr/local/bin
}

install_ninja() {
    rm -f /usr/local/bin/ninja
    cp "$(readlink -f /opt/compiler-explorer/ninja/ninja)" /usr/local/bin
}

######################
# Debugging a weird apparent race condition at boot that means we don't get the "cpu" delegation
# despite the cgcreates below all succeeding.
# See https://github.com/compiler-explorer/infra/issues/1761
log_cgroups() {
    echo "Cgroup setup diagnostics:"
    echo "Root cgroup.subtree_control: $(cat /sys/fs/cgroup/cgroup.subtree_control)"
    for cgroup in ce-compile ce-sandbox; do
        if [ -d "/sys/fs/cgroup/$cgroup" ]; then
            echo "$cgroup exists: YES"
            echo "  controllers: $(cat /sys/fs/cgroup/$cgroup/cgroup.controllers)"
            echo "  subtree_control: $(cat /sys/fs/cgroup/$cgroup/cgroup.subtree_control)"
            if [ -f "/sys/fs/cgroup/$cgroup/cpu.max" ]; then
                echo "  cpu.max exists: YES"
            else
                echo "  cpu.max exists: NO"
            fi
        else
            echo "$cgroup exists: NO"
        fi
    done
}

setup_cgroups() {
    ######################
    # Debugging a weird apparent race condition at boot that means we don't get the "cpu" delegation
    # despite the cgcreates below all succeeding.
    # See https://github.com/compiler-explorer/infra/issues/1761
    # TODO(mattgodbolt) 2025-08-20 we should no longer need this or log_cgroups. Check for any
    # times we see the "CPU controller missing" message and after a few weeks if no problems,
    # consider removing this complexity.
    echo "Current cgroup.subtree_control: $(cat /sys/fs/cgroup/cgroup.subtree_control)"
    if ! grep -q cpu /sys/fs/cgroup/cgroup.subtree_control; then
        echo "CPU controller missing, adding it"
        echo "+cpu" > /sys/fs/cgroup/cgroup.subtree_control
    fi
    ######################

    if grep cgroup2 /proc/filesystems; then
        cgcreate -a ${CE_USER}:${CE_USER} -g memory,pids,cpu:ce-sandbox
        cgcreate -a ${CE_USER}:${CE_USER} -g memory,pids,cpu:ce-compile
        chown ${CE_USER}:root /sys/fs/cgroup/cgroup.procs
    else
        cgcreate -a ${CE_USER}:${CE_USER} -g memory,pids,cpu,net_cls:ce-sandbox
        cgcreate -a ${CE_USER}:${CE_USER} -g memory,pids,cpu,net_cls:ce-compile
    fi

    ######################
    # Debugging, again see above
    log_cgroups
    ######################
}

mount_nosym() {
    mkdir -p /nosym
    # Idempotent so a service restart doesn't stack another bind mount.
    mountpoint -q /nosym && return
    mount -onosymfollow --bind / /nosym
    # seems to need a remount to pick it up properly on our version of Ubuntu (but not 23.10)
    mount -oremount,nosymfollow --bind / /nosym
}

# Host-side protections the sandbox relies on. Nothing else verifies them, so check each one before
# starting the server and refuse to start if any has regressed.
check_sandbox_preconditions() {
    local failed=0
    local path offender

    if ! findmnt -n -o VFS-OPTIONS --mountpoint /nosym | tr ',' '\n' | grep -qx nosymfollow; then
        echo "Sandbox precondition failed: /nosym is not mounted with nosymfollow"
        failed=1
    fi

    for path in /usr/local/bin/nsjail /opt/node "${DEPLOY_DIR}" "${PWD}/init" "${PWD}/start-support.sh" "${PWD}/site-${ENV}.sh" \
        "${PWD}/site-profile-common.sh" \
        /etc/auto.master.d/cefs.autofs /etc/auto.cefs /etc/auto.cefs.sub; do
        if [[ ! -e "${path}" ]]; then
            echo "Sandbox precondition failed: ${path} is missing"
            failed=1
            continue
        fi
        offender=$(first_unprotected_path "${path}")
        if [[ -n "${offender}" ]]; then
            echo "Sandbox precondition failed: ${offender} is not root-owned or is writable by others"
            failed=1
        fi
    done

    if [[ "$(cat /proc/sys/kernel/perf_event_paranoid)" != 4 ]]; then
        echo "Sandbox precondition failed: kernel.perf_event_paranoid is not 4"
        failed=1
    fi

    if [[ "$(cat /proc/sys/kernel/core_pattern)" == '|'* ]]; then
        echo "Sandbox precondition failed: kernel.core_pattern runs a helper on the host"
        failed=1
    fi

    if grep -q '^tls ' /proc/modules; then
        echo "Sandbox precondition failed: the tls kernel module is loaded"
        failed=1
    fi

    if [[ "$(modprobe --show-depends tls 2>/dev/null | tail -n 1)" != 'install /bin/false'* ]]; then
        echo "Sandbox precondition failed: the tls kernel module is not blocked from loading"
        failed=1
    fi

    if ! cmp -s "${PWD}/init/auto.cefs.sub" /etc/auto.cefs.sub; then
        echo "Sandbox precondition failed: /etc/auto.cefs.sub differs from init/auto.cefs.sub"
        failed=1
    fi

    offender=$(findmnt -rn -t squashfs -o TARGET,VFS-OPTIONS \
        | awk '$1 ~ "^/cefs/" && !($2 ~ /(^|,)ro(,|$)/ && $2 ~ /(^|,)nosuid(,|$)/ && $2 ~ /(^|,)nodev(,|$)/) {print $1; exit}')
    if [[ -n "${offender}" ]]; then
        echo "Sandbox precondition failed: ${offender} is not mounted ro,nosuid,nodev"
        failed=1
    fi

    return "${failed}"
}

# The load balancer, its health checks and our own scripts reach the app on port 80, but the app runs as an
# unprivileged user. Let unprivileged processes bind ports from 80 up, so the app can listen on port 80 itself
# without a proxy or NAT in front of it. Ports below 80, such as SSH, stay privileged. The setting is per network
# namespace, so it doesn't reach the sandboxes, which each get a fresh one. Containers usually start with it at 0
# already, and may not allow changing it, so only lower it when it is above 80.
allow_unprivileged_http_port() {
    local current
    current=$(sysctl -n net.ipv4.ip_unprivileged_port_start)
    if ((current > 80)); then
        sysctl -w net.ipv4.ip_unprivileged_port_start=80
    fi
}

install_ce_router() {
    local latest_version

    if ! latest_version=$(curl -sf https://api.github.com/repos/compiler-explorer/ce-router/releases/latest | jq -er '.tag_name'); then
        echo "Failed to look up the latest ce-router version"
        return
    fi

    if ! curl -sfL "https://github.com/compiler-explorer/ce-router/releases/download/${latest_version}/ce-router-${latest_version}.zip" -o /tmp/ce-router.zip; then
        echo "Failed to download ce-router version ${latest_version}"
        return
    fi
    unzip -q -o /tmp/ce-router.zip -d /infra/.deploy
    chmod -R go-w /infra/.deploy
    rm -f /tmp/ce-router.zip

    echo "${latest_version}" > /infra/.deploy/ce-router-version
    echo "Installed ce-router version ${latest_version}"
}
