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

`ce admin login` opens a shell on the admin node, and `ce admin mount-efs` mounts its `/efs` read-only with sshfs.
Both use your ssh key (set `CE_ADMIN_SSH_KEY` or pass `-i KEYFILE` to `login` for one that isn't in your agent) and
log in as `ubuntu`.

By default they connect to the node's public IP on port 22. Add `--ssm` to go through AWS Session Manager instead,
addressing the node by instance id; your normal AWS credentials authorise the session. This needs the AWS CLI v2
and the Session Manager plugin on your machine:

- AWS CLI v2: https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html
- Session Manager plugin: https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html
  (Ubuntu/Debian: install the `.deb` from that page; macOS: `brew install --cask session-manager-plugin`)

`ce` says how to install the plugin if it's missing.

`--mosh` only works on the direct path (mosh needs its own UDP ports, which Session Manager can't carry), so
`--ssm --mosh` is an error. Once the admin node's inbound ports close, mosh goes away.

# Built compilers

Status page to our daily built compilers https://compiler-explorer.github.io/compiler-workflows/build-status

# Cleaning up old AMIs

Something like:

```bash
$ npx aws-amicleaner --region 'us-east-1' \
    --exclude-in-use --verbose \
    --exclude-newest=2 --exclude-days 7 \
    --include-name 'compiler-explorer*'
```

# Deploying the admin site and associated lambda

- If you had to change the Python lambda code:
- `make terraform-apply` - will build and update the python bundle and updates the endpoints/balancer config to point at
  the new lambda zip
- `make update-admin` - deploys the admin site HTML and CSS etc

Note that the events lambda is `npm`-based and doesn't work in quite the same way, see `make upload-events-lambda` then
manually `make terraform-apply` after.
