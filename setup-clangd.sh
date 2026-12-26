#!/bin/bash

set -exuo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONF="${DIR}/init/clangd"
RELEASE="${RELEASE:-/tmp/ce-clangd.tar.gz}"
NSJAIL_COMMIT=af90d218f0ccdcc6cc5f0a489a37d11e4add3b31
NODE_VERSION=26.15.1
NODE_SHA256=382e7f8a496c242fcfa2063d23d7904cb5b0629a6cb059e26548f047511e41ae
EFS_HOST=fs-db4c8192.efs.us-east-1.amazonaws.com

export DEBIAN_FRONTEND=noninteractive

echo "$(cat "${DIR}/clangd-release.sha256")  ${RELEASE}" | sha256sum --check --strict

systemctl disable --now apt-daily{,-upgrade}.{service,timer} unattended-upgrades.service || true
echo 'APT::Install-Recommends "false";' >/etc/apt/apt.conf.d/99-no-install-recommends
echo 'Acquire::Retries "5";' >/etc/apt/apt.conf.d/99-retries
apt-get purge -y --auto-remove unattended-upgrades
apt-get -y -o APT::Update::Error-Mode=any update
apt-get -y dist-upgrade
apt-get -y install \
    apparmor \
    autofs \
    curl \
    libatomic1 \
    libc6-dev \
    libc6-dev-i386 \
    libnl-route-3-200 \
    libprotobuf32t64 \
    libstdc++6 \
    linux-libc-dev \
    nfs-common \
    nftables \
    util-linux \
    xz-utils \
    zlib1g
ln -sf /usr/include/locale.h /usr/include/xlocale.h

BUILD_PACKAGES=(bison flex g++ gcc git libnl-route-3-dev libprotobuf-dev make pkg-config protobuf-compiler unzip)
apt-mark showmanual >/tmp/manual-before
apt-get -y install "${BUILD_PACKAGES[@]}"
git clone --branch ce https://github.com/compiler-explorer/nsjail.git /tmp/nsjail
git -C /tmp/nsjail checkout --detach "${NSJAIL_COMMIT}"
git -C /tmp/nsjail submodule update --init --recursive
make -C /tmp/nsjail "-j$(nproc)"
install -o root -g root -m 755 /tmp/nsjail/nsjail /usr/local/bin/nsjail
rm -rf /tmp/nsjail
if [[ "${SKIP_ADMIN_KEY:-}" != 1 ]]; then
    curl -sSfL https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip -o /tmp/awscliv2.zip
    unzip -q /tmp/awscliv2.zip -d /tmp/awscli
    /tmp/awscli/aws/dist/aws s3 cp s3://compiler-explorer/authorized_keys/admin.key - >>/home/ubuntu/.ssh/authorized_keys
    rm -rf /tmp/awscli /tmp/awscliv2.zip
fi
comm -13 <(sort /tmp/manual-before) <(apt-mark showmanual | sort) | xargs --no-run-if-empty apt-mark auto
apt-get -y autoremove --purge
rm -f /tmp/manual-before
/usr/local/bin/nsjail --help >/dev/null 2>&1

curl -sSfL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz" -o /tmp/node.tar.xz
echo "${NODE_SHA256}  /tmp/node.tar.xz" | sha256sum --check --strict
mkdir /opt/node
tar --no-same-owner --strip-components=1 -xJf /tmp/node.tar.xz -C /opt/node
rm -rf /tmp/node.tar.xz /opt/node/lib/node_modules /opt/node/bin/{npm,npx,corepack}
/opt/node/bin/node --version

mkdir /opt/ce-clangd
tar --no-same-owner --strip-components=1 -xzf "${RELEASE}" -C /opt/ce-clangd
rm -f "${RELEASE}"
chown -R root:root /opt/ce-clangd /opt/node
chmod -R u=rwX,go=rX /opt/ce-clangd /opt/node
test -f /opt/ce-clangd/dist/index.js
test -f /opt/ce-clangd/dist/fetch-catalogue.js

adduser --system --group --no-create-home --home /nonexistent ce-clangd
adduser --system --group --no-create-home --home /nonexistent ce-catalogue

systemctl mask apport.service ctrl-alt-del.target ModemManager.service multipathd.{service,socket} rpcbind.{service,socket} udisks2.service
install -o root -g root -m 644 "${CONF}/sysctl.conf" /etc/sysctl.d/99-zz-ce-clangd.conf
rm -f /etc/sysctl.d/10-ptrace.conf
echo 'install tls /bin/false' >/etc/modprobe.d/ce-disable-tls.conf
update-initramfs -u

install -o root -g root -m 644 "${CONF}/nsjail.apparmor" /etc/apparmor.d/usr.local.bin.nsjail
apparmor_parser -Q /etc/apparmor.d/usr.local.bin.nsjail
install -o root -g root -m 644 "${CONF}/nftables.conf" /etc/nftables.conf
nft --check --file /etc/nftables.conf
systemctl enable nftables.service

mkdir -p /efs /cefs /opt/compiler-explorer /etc/systemd/system/autofs.service.d
if [[ "${SKIP_NFS_SETUP:-}" != 1 ]]; then
    echo "${EFS_HOST}:/ /efs nfs nfsvers=4.1,rsize=1048576,wsize=1048576,hard,timeo=600,retrans=2,noresvport,ro,nosuid,nodev,_netdev 0 0" >>/etc/fstab
fi
echo "/efs/compiler-explorer /opt/compiler-explorer none bind,ro,nosuid,nodev,x-systemd.requires-mounts-for=/efs 0 0" >>/etc/fstab
printf '[Service]\nLimitNOFILE=65536\n' >/etc/systemd/system/autofs.service.d/limits.conf
printf '%s -fstype=autofs program:/etc/auto.cefs.sub\n' {{0..9},{a..f}}{{0..9},{a..f}} > /etc/auto.cefs
install -o root -g root -m 755 "${DIR}/init/auto.cefs.sub" /etc/auto.cefs.sub
echo "/cefs /etc/auto.cefs" >/etc/auto.master.d/cefs.autofs

install -o root -g root -m 644 "${CONF}/ce-clangd.env" /etc/ce-clangd.env
install -o root -g root -m 644 "${CONF}"/ce-clangd{,-catalogue}.service "${CONF}/ce-clangd-catalogue.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable ce-clangd.service ce-clangd-catalogue.timer autofs.service
