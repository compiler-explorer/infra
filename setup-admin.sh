#!/bin/bash

set -exuo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${DIR}"

if [[ "${1:-}" != "--updated" ]]; then
  sudo -u ubuntu git -C "${DIR}" pull
  pwd
  exec bash "${BASH_SOURCE[0]}" --updated
  exit 0
fi

# setup-common.sh expects the checkout at /infra, as on every other image.
ln -sfn "${DIR}" /infra

# The install type is the first argument; setup-common.sh ignores INSTALL_TYPE in the environment.
env EXTRA_NFS_ARGS="" "${DIR}/setup-common.sh" admin

# Installs and builds write to /opt/compiler-explorer and its neighbours, which live on EFS.
if ! grep -q " /opt nfs" /etc/fstab; then
  echo "fs-db4c8192.efs.us-east-1.amazonaws.com:/ /opt nfs nfsvers=4.1,rsize=1048576,wsize=1048576,hard,timeo=600,retrans=2,noresvport 0 0" >>/etc/fstab
fi
mount -a

# python3.8 is not in noble's repos; deadsnakes provides it (as on the build/runner nodes).
apt-get -y install software-properties-common
add-apt-repository -y ppa:deadsnakes/ppa
apt-get -y update

# ce_install runs its install scripts on this node, and runs each compiler to check that it installed.
# Some of these packages are here only for that, such as gcc, bzip2 and the runtime libraries.
apt -y install \
  autojump \
  binutils \
  bubblewrap \
  bzip2 \
  cronic \
  ec2-instance-connect \
  fish \
  gcc \
  gdb \
  jq \
  lib32stdc++6 \
  libc6-dev-i386 \
  libgfortran5 \
  libquadmath0 \
  m4 \
  make \
  python3 \
  python3-venv \
  python3.8 \
  python3.8-venv \
  squashfs-tools-ng \
  subversion \
  tmux \
  upx \
  zlib1g-dev
chsh ubuntu -s /usr/bin/fish

cd /home/ubuntu/infra

# No ssh key is installed here: this script also runs inside the packer build, and a key made
# there would be baked into the image. The node's key is made on the node itself and never
# leaves it; run init-admin-ssh-key.sh once after first boot.
mkdir -p /home/ubuntu/.ssh/controlmasters
cat > /home/ubuntu/.ssh/config <<EOF
Host *
  ControlMaster auto
  ControlPath ~/.ssh/controlmasters/%r@%h:%p
  ControlPersist 10
EOF
chown -R ubuntu:ubuntu /home/ubuntu/.ssh
chown -R ubuntu:ubuntu /home/ubuntu/infra

# A copy owned by root: PAM runs it as root, so it mustn't run from the ubuntu-owned checkout.
install -o root -g root -m 755 init/log-ssm-ssh-login.sh /usr/local/sbin/log-ssm-ssh-login
PAM_LINE='session optional pam_exec.so quiet /usr/local/sbin/log-ssm-ssh-login'
grep -qxF "${PAM_LINE}" /etc/pam.d/sshd || echo "${PAM_LINE}" >>/etc/pam.d/sshd

sudo -u ubuntu fish setup.fish
# fish only loads a prompt from the functions directory.
sudo -u ubuntu mkdir -p /home/ubuntu/.config/fish/functions
sudo -u ubuntu ln -sf /home/ubuntu/infra/admin/fish_prompt.fish /home/ubuntu/.config/fish/functions/fish_prompt.fish
crontab -u ubuntu crontab.admin
crontab crontab.root.admin

# The `ce` tools and their python environment, which cron jobs and Actions jobs both use.
sudo -u ubuntu make -C /home/ubuntu/infra ce

# GitHub Actions runner software for the "admin" label (deploy checks, compiler discovery, nightly
# installs). Only the software goes in the image: registering needs a short-lived token and
# leaves credentials on disk, so that is done on the node by init-admin-actions-runner.sh.
# The runner keeps itself up to date once registered, so the pin only matters for the first run.
ACTIONS_RUNNER_VERSION=2.339.1
ACTIONS_RUNNER_SHA256=54f810059f43463d2caf9d57fec2fc04fab8f57fd207c6d77be57ff7f07ba11f
if [[ ! -d /home/ubuntu/actions-runner ]]; then
  curl -sfL -o /tmp/actions-runner.tar.gz \
    "https://github.com/actions/runner/releases/download/v${ACTIONS_RUNNER_VERSION}/actions-runner-linux-x64-${ACTIONS_RUNNER_VERSION}.tar.gz"
  echo "${ACTIONS_RUNNER_SHA256}  /tmp/actions-runner.tar.gz" | sha256sum -c -
  mkdir /home/ubuntu/actions-runner
  tar -xzf /tmp/actions-runner.tar.gz -C /home/ubuntu/actions-runner
  rm /tmp/actions-runner.tar.gz
  /home/ubuntu/actions-runner/bin/installdependencies.sh
  chown -R ubuntu:ubuntu /home/ubuntu/actions-runner
fi

echo admin-node >/etc/hostname
hostname admin-node
sed -i "/127.0.0.1/c 127.0.0.1 localhost admin-node" /etc/hosts
mkdir -p /etc/cloud/cloud.cfg.d
echo "preserve_hostname: true" >/etc/cloud/cloud.cfg.d/99-ce.cfg

mkdir -p /etc/sysctl.d
echo "vm.min_free_kbytes=65536" >/etc/sysctl.d/99-ce.conf
sysctl -p /etc/sysctl.d/99-ce.conf
