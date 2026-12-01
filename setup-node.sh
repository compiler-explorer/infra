#!/bin/bash

set -exuo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

env EXTRA_NFS_ARGS=",ro" "${DIR}/setup-common.sh"

apt-get -y update
apt-get -y install software-properties-common
dpkg --add-architecture i386
add-apt-repository ppa:deadsnakes/ppa
# bubblewrap is not for the node itself: the GitHub runner boots this image,
# and ce_install stages script-type installables inside bwrap under CEFS.
apt-get install -y \
    binutils-multiarch \
    bison \
    bubblewrap \
    bzip2 \
    cgroup-tools \
    curl \
    dos2unix \
    file \
    flex \
    g++ \
    gawk \
    gcc \
    gnat \
    jq \
    libapparmor-dev \
    libcap2-bin \
    libc6-dev:i386 \
    libc6-dev-i386 \
    libdatetime-perl \
    libelf-dev \
    libffi-dev \
    libgmp3-dev \
    libnginx-mod-http-brotli-filter \
    libnl-route-3-dev \
    libpciaccess0 \
    libprotobuf-dev \
    libstdc++6:i386 \
    libwww-perl \
    linux-libc-dev \
    make \
    nfs-common \
    nginx \
    patch \
    pkg-config \
    protobuf-compiler \
    python-is-python3 \
    python3-pip \
    python3-venv \
    python3.8 \
    s3cmd \
    subversion \
    texinfo \
    unzip \
    wget \
    xz-utils

# perf only works with the kernel it was built for. The image boots the newest kernel installed,
# which may be newer than the one running this bake, since setup-common.sh does a dist-upgrade.
# Install the tools for exactly that kernel rather than the linux-tools-aws metapackage, which could
# resolve to a newer kernel if one is published between the two apt-get updates.
BOOT_KERNEL=$(find /boot -maxdepth 1 -name 'vmlinuz-*-aws' -printf '%f\n' | sed 's/^vmlinuz-//' | sort -V | tail -n1)
apt-get install -y "linux-tools-${BOOT_KERNEL}"

# Workaround for older Clang versions (3.5-4.0) that expect xlocale.h,
# which was removed in newer glibc (folded into locale.h).
# See https://github.com/compiler-explorer/compiler-explorer/issues/7515
ln -sf /usr/include/locale.h /usr/include/xlocale.h

pushd /tmp
git clone --recursive --branch ce https://github.com/compiler-explorer/nsjail.git
cd nsjail
make "-j$(nproc)"
cp nsjail /usr/local/bin/nsjail
# Ubuntu 24.04+ needs AppArmor configuration to run unprivileged
. /etc/os-release
if [[ "$ID" == "ubuntu" ]] && [[ "${VERSION_ID%%.*}" -ge 24 ]]; then
    cat > /etc/apparmor.d/usr.local.bin.nsjail <<EOF
#include <tunables/global>

/usr/local/bin/nsjail flags=(unconfined) {
userns,
}
EOF
    apparmor_parser -r /etc/apparmor.d/usr.local.bin.nsjail
fi
popd

pushd /tmp
git clone --branch ce https://github.com/compiler-explorer/dumb-init
cd dumb-init
make
cp dumb-init /usr/local/bin/dumb-init
popd


pushd /opt
# node.js
TARGET_NODE_VERSION="v$(cat "${DIR}/node-version")"
echo "Installing node ${TARGET_NODE_VERSION}"
curl -sL "https://nodejs.org/dist/${TARGET_NODE_VERSION}/node-${TARGET_NODE_VERSION}-linux-x64.tar.xz" | tar --no-same-owner -xJf - && mv "node-${TARGET_NODE_VERSION}-linux-x64" node
popd

cp nginx/nginx.conf /etc/nginx/nginx.conf
systemctl restart nginx

cp /infra/init/compiler-explorer.service /lib/systemd/system/compiler-explorer.service
systemctl daemon-reload
systemctl enable compiler-explorer

adduser --system --group --home /home/ce ce
