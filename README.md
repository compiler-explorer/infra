# Compiler Explorer Infrastructure

A whole bag of scripts and AWS config to run [Compiler Explorer](https://gcc.godbolt.org).

Of most use to the casual observer is probably the code in `bin/ce_install` - a tool to install the
Compiler Explorer compilers to `/opt/compiler-explorer`. In particular, the open source compilers can be
installed by anyone by running:

```bash
$ make ce  # this installs python modules etc
$ ./bin/ce_install install compilers
```

This will grab all the open source compilers and put them in `/opt/compiler-explorer` (which must be writable by
the current user). To get the beta and nightly-built latest compilers, add the parameter `--enable nightly` to the
command.

To list installation candidates, use `./bin/ce_install list`. A single installation can be installed by name.

More info can be found [here](https://github.com/compiler-explorer/infra/blob/main/docs/installing_compilers.md)

# Logging in to the admin node

`ce admin login` opens a shell on the admin node as `ubuntu`, and `ce admin exec` runs one command there. Both go
through AWS Session Manager, addressing the node by instance id, so your AWS credentials decide who may connect. Before
connecting they push your ssh public key with EC2 Instance Connect, which authorises it for 60 seconds, then ssh offers
exactly that key. The key is `-i KEYFILE` (`--identity-file` for `exec`), else `CE_ADMIN_SSH_KEY`, else the first key in
your ssh agent. The node keeps no keys for people, so if the push is refused there is no way in and `ce` stops there.

`make ce` fetches a pinned, checksummed copy of AWS's Session Manager plugin into `.session-manager-plugin/`, and `ce`
uses that copy, so there's nothing to install by hand except the AWS CLI v2 itself
(https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html). The plugin version and checksums live
in `bin/lib/ssm_plugin.py`.

`ce admin login --tmux` attaches to the node's shared tmux session instead. If the connection drops, because your laptop
slept or changed network, it reconnects and attaches again. It exits when you detach or end the session. If your AWS
sign-in has expired by the time it reconnects, it says so and keeps trying: run `aws sso login` in another terminal and
it carries on. A key given as a file is read again on each reconnect, so if it has a passphrase, load it into your ssh
agent and leave out `-i` and `CE_ADMIN_SSH_KEY`. Set `CE_ADMIN_TMUX=1` to use tmux every time; `--no-tmux` then gives a
plain shell.

For plain `ssh` and `scp`, add this to `~/.ssh/config`, with the path to your infra checkout:

```
Host ce-admin
    User ubuntu
    ProxyCommand /path/to/infra/bin/ce admin ssh-proxy %p
    UserKnownHostsFile /dev/null
    StrictHostKeyChecking no
```

`ce admin ssh-proxy` pushes the same key `ce admin login` would (set `CE_ADMIN_SSH_KEY` if ssh would otherwise offer a
different one first), then becomes the Session Manager tunnel. The host key changes whenever the node is rebuilt, and
the tunnel already goes to the instance AWS named, hence the two host key lines.

Logins over Session Manager reach sshd from 127.0.0.1, so `auth.log` can't say where they came from. A PAM hook logs the
SSM session behind each one (`grep ce-ssm-login /var/log/auth.log`). The session id starts with the IAM user name and
matches the `StartSession` event in CloudTrail, which has the source address.

The node has no inbound ports. If the ssh path breaks (Instance Connect refusing keys, sshd misconfigured), Session
Manager can still open a plain shell, as `ssm-user` (with sudo) rather than `ubuntu`, with no ssh involved:

```
id=$(aws ec2 describe-instances --filters Name=tag:Name,Values=AdminNode Name=instance-state-name,Values=running \
    --query 'Reservations[].Instances[].InstanceId' --output text)
PATH="$PWD/.session-manager-plugin:$PATH" aws ssm start-session --target "$id"
```

If Session Manager itself is down, add an ingress rule for port 22 from your own address to `AdminNodeSecGroup` in
`terraform/security.tf` and apply. Then push a key and connect within 60 seconds, and remove the rule again afterwards:

```
aws ec2-instance-connect send-ssh-public-key --instance-id "$id" --instance-os-user ubuntu \
    --ssh-public-key file://$HOME/.ssh/id_ed25519.pub
ssh -i ~/.ssh/id_ed25519 ubuntu@<public ip>
```

# Built compilers

Status page to our daily built compilers https://compiler-explorer.github.io/compiler-workflows/build-status

# Cleaning up old AMIs

`ce admin cleanup` lists the old AMIs, and the snapshots nothing uses any more, that it would remove. Add `--no-dry-run`
to remove them. It only considers AMIs tagged `AmiCleanup=auto`.

# Deploying the admin site and associated lambda

- `make terraform-apply` - builds and uploads the Python and events lambda bundles if they changed, then applies
  Terraform, which points the lambdas at the new bundles
- `make update-admin` - deploys the admin site HTML and CSS etc
