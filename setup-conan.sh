#!/bin/bash

set -ex

CE_USER=ce
# Match the legacy bionic conan-node's ce uid/gid (`id ce` -> uid=111(ce) gid=115(ce))
# so files on the reattached data volume keep their owner and no chown is needed
# on cutover or rollback. If these ever diverge from /etc/passwd on the live host,
# update them before baking; a mismatch turns rollback into a recursive chown.
CE_UID=111
CE_GID=115
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${DIR}"
NODE_VERSION="v$(cat "${DIR}/node-version")"

if [[ "$1" != "--updated" ]]; then
    sudo -u ubuntu git -C "${DIR}" pull
    pwd
    exec bash "${BASH_SOURCE[0]}" --updated
    exit 0
fi

# https://askubuntu.com/questions/132059/how-to-make-a-package-manager-wait-if-another-instance-of-apt-is-running
wait_for_apt() {
    while fuser /var/lib/dpkg/lock >/dev/null 2>&1; do
        echo "Waiting for other software managers to finish..."
        sleep 5
    done
}

# Sometimes it seems auto apt takes a while to kick in...
sleep 5
wait_for_apt
sleep 5
wait_for_apt

# Same reasoning as setup-common.sh: a 503 from the regional mirror is only a
# warning, and the install below then blames the packages rather than the index.
echo 'Acquire::Retries "5";' > /etc/apt/apt.conf.d/99-retries

apt-get -y -o APT::Update::Error-Mode=any update
apt-get -y upgrade
apt-get -y install \
    unzip wget mosh fish jq ssmtp cronic upx \
    python3-pip python3-venv \
    sqlite3 \
    lvm2 rsyslog
apt-get -y autoremove

# Keep the kernel TLS module out, as setup-common.sh does for the other images (see the note
# there). This script does not run setup-common.sh, so it needs its own copy.
echo 'install tls /bin/false' >/etc/modprobe.d/ce-disable-tls.conf
if command -v update-initramfs >/dev/null; then
    update-initramfs -u
fi

# Nothing on this box needs unprivileged user namespaces.
echo 'kernel.unprivileged_userns_clone=0' >/etc/sysctl.d/99-ce-no-userns.conf
sysctl -p /etc/sysctl.d/99-ce-no-userns.conf

# Unattended upgrades run needrestart, which restarts services that still use the old libraries. For
# ce-conan a restart also deploys whatever has been merged to conanproxy (start-conan.sh pulls it), so
# leave it to a person: needrestart lists the unit as deferred, and `ce conan restart` restarts it.
mkdir -p /etc/needrestart/conf.d
cat >/etc/needrestart/conf.d/ce-conan.conf <<'EOF'
$nrconf{override_rc}->{qr(^ce-conan\.service$)} = 0;
EOF

# Install AWS CLI v2 (system pip is PEP 668-restricted on noble)
pushd /tmp
curl -sL "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip" -o "awscliv2.zip"
unzip -q awscliv2.zip
./aws/install
rm -rf aws awscliv2.zip
popd

# Create ce group/user with the legacy uid/gid; explicit --home because adduser
# --system defaults to /nonexistent on noble, which would break the venv below.
groupadd --system --gid "${CE_GID}" "${CE_USER}"
useradd --system --uid "${CE_UID}" --gid "${CE_GID}" \
    --home-dir "/home/${CE_USER}" --shell /usr/sbin/nologin "${CE_USER}"
mkdir -p /home/${CE_USER}/.conan_server
chown -R ${CE_USER}:${CE_USER} /home/${CE_USER}

# Data volume is LVM (created on the legacy bionic instance). Mounted at first boot
# from the existing /etc/fstab below; do not mount during AMI bake — the volume
# will not be present.
echo "/dev/data/datavol       /home/${CE_USER}/.conan_server   ext4   defaults,user=${CE_USER}       0 0
" >>/etc/fstab

# setup conan-server in a venv. Pinned to 1.66.0 (the last v1 release).
# Builders run conan==1.59 (init/start-builder.sh:35), but 1.59 transitively
# pins PyYAML<=6.0, which has no Python 3.12 wheel and fails to build from
# source against modern Cython ('build_ext' has no attribute 'cython_sources').
# 1.66 relaxes the PyYAML pin and installs cleanly. v1 wire protocol is stable
# across the 1.x series, so 1.66 server <-> 1.59 client is fine. v2 would be a
# hard break.
#
# The venv is root-owned and outside the ce user's home: the server runs as ce, and must not be
# able to change the code it runs (a file written into its own site-packages is loaded at the
# next start). /home/ce is ce-owned, so a root-owned venv inside it could still be swapped out.
CONAN_VENV=/opt/ce-conan-venv
python3 -m venv "${CONAN_VENV}"
"${CONAN_VENV}/bin/pip" install 'conan==1.66.0' gunicorn
chown -R root:root "${CONAN_VENV}"
chmod -R go-w "${CONAN_VENV}"
# Fail the bake if the ce user can write anywhere in it, or cannot run it. Both checks run from /
# because the ce user cannot enter this script's directory yet (/home/ubuntu is opened up below),
# and gunicorn refuses to start from a directory it cannot enter.
if (cd / && sudo -u ${CE_USER} find "${CONAN_VENV}" -writable -print -quit) | grep -q .; then
    echo "conan venv is writable by ${CE_USER}" >&2
    exit 1
fi
(cd / && sudo -u ${CE_USER} "${CONAN_VENV}/bin/gunicorn" --version)

# The server's configuration and plugin directory live here, not on the data volume: the server loads
# code from the plugin directory and takes its users and permissions from the configuration, so the
# service user gets to read them and nothing more. start-conan.sh writes server.conf at each start.
# version.txt is what the server would otherwise try to create on first run.
CONAN_HOME=/opt/ce-conan-home
mkdir -p "${CONAN_HOME}/plugins/authenticator" "${CONAN_HOME}/plugins/authorizer"
echo -n "1.66.0" >"${CONAN_HOME}/version.txt"
chown -R root:${CE_USER} "${CONAN_HOME}"
chmod -R u=rwX,g=rX,o= "${CONAN_HOME}"
# The request-path check the server runs behind (see init/conan_guard.py).
mkdir -p /opt/ce-conan-guard
cp "${DIR}/init/conan_guard.py" /opt/ce-conan-guard/
chown -R root:root /opt/ce-conan-guard
chmod -R go-w /opt/ce-conan-guard
if (cd / && sudo -u ${CE_USER} find "${CONAN_HOME}" /opt/ce-conan-guard -writable -print -quit) | grep -q .; then
    echo "conan configuration or guard is writable by ${CE_USER}" >&2
    exit 1
fi

# Make /home/ubuntu world-traversable so the ce user can reach conanproxy and
# the node binary at runtime. Noble defaults adduser HOME_MODE to 0750; bionic
# was 0755, which is what start-conan.sh's `sudo -u ce -H /home/ubuntu/...`
# silently relied on.
chmod 755 /home/ubuntu

# setup conanproxy
mkdir -p /home/ubuntu/ceconan
cd /home/ubuntu/ceconan
git clone https://github.com/compiler-explorer/conanproxy.git

# setup node
cd /home/ubuntu

rm -Rf node
wget "https://nodejs.org/dist/${NODE_VERSION}/node-${NODE_VERSION}-linux-x64.tar.xz"
tar -xf "node-${NODE_VERSION}-linux-x64.tar.xz"
mv "node-${NODE_VERSION}-linux-x64" node
chown -Rf root:root node

# quick smoke test of this node version
node/bin/node --version

# setup daemon
cp /home/ubuntu/infra/init/ce-conan.service /lib/systemd/system/ce-conan.service
systemctl daemon-reload
systemctl enable ce-conan


# setup logging
mkdir -p /root/.aws /home/ubuntu/.aws
echo -e "[default]\nregion=us-east-1" | tee /root/.aws/config /home/ubuntu/.aws/config
chown -R ubuntu /home/ubuntu/.aws

get_conf() {
    aws ssm get-parameter --name "$1" | jq -r .Parameter.Value
}

LOG_DEST_HOST=$(get_conf /compiler-explorer/logDestHost)
LOG_DEST_PORT=$(get_conf /compiler-explorer/logDestPort)
PTRAIL='/etc/rsyslog.d/99-papertrail.conf'
cat >"${PTRAIL}" <<RSYSLOG_EOF
# Don't forward rsyslog's own local-write-failure messages. With a full disk,
# every failed write to /var/log/* generates more of them (including for the
# failures they themselves cause), flooding the remote destination at hundreds
# of thousands of messages per minute and exhausting the log quota.
# See https://github.com/compiler-explorer/compiler-explorer/issues/8811
if \$programname == 'rsyslogd' and (\$msg contains 'write error' or \$msg contains 'message lost' or \$msg contains 'messages lost') then stop
*.*          @${LOG_DEST_HOST}:${LOG_DEST_PORT}
RSYSLOG_EOF
service rsyslog restart

# Install grafana-agent. Conan-node has a real data mount at
# /home/ce/.conan_server, so override FS_IGNORE to let it through. We'd
# rather express this as an allowlist ('only / and /home/ce/.conan_server')
# but grafana-agent's node_exporter integration only exposes the deny side
# (filesystem_mount_points_exclude). The denylist below covers every mount
# type we know to be noisy or high-cardinality (kernel, tmpfs, snap, EFS,
# CEFS, docker), so if we ever add anything fundamentally new -- a different
# autofs, a sidecar container's overlay -- update this regex before the
# Grafana Cloud bill notices.
FS_IGNORE='^/(dev|proc|sys|run|tmp|snap|boot|cefs|efs|var/lib/(docker|snapd))($|/)' /home/ubuntu/infra/grafana/install-agent.sh

# ---

cd /home/ubuntu/

mkdir -p /home/ubuntu/.ssh
# Only the admin node's key, as in setup-common.sh.
aws s3 cp s3://compiler-explorer/authorized_keys/admin.key - >>/home/ubuntu/.ssh/authorized_keys
chown -R ubuntu /home/ubuntu/.ssh

chown -R ubuntu:ubuntu /home/ubuntu/.ssh
chown -R ubuntu:ubuntu /home/ubuntu/infra

echo conan-node > /etc/hostname
hostname conan-node
sed -i "/127.0.0.1/c 127.0.0.1 localhost conan-node" /etc/hosts
mkdir -p /etc/cloud/cloud.cfg.d
echo "preserve_hostname: true" >/etc/cloud/cloud.cfg.d/99-ce.cfg
