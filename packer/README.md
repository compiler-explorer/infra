# Debugging packer builds.

It can be useful to debug what's going on in the packer build.

You can push to a branch and then run the packer build on your branch with debug output which will ask before each
operation and also let you `ssh` into the remote machine. Once the Step "Wating for instance to be ready" is reached you
can `ssh` into the machine and debug what's going on.

Run the packer with something like like:

```bash
git:mg/gpu $ git commit -am "WIP" && \
  git push -u && \
  make packer-gpu-node EXTRA_ARGS="-debug -var BRANCH='mg/gpu'"
```

Then you can `ssh`, through AWS Session Manager as Packer itself does. Add this to `~/.ssh/config`, with the path to your
infra checkout (`make ce` fetches the Session Manager plugin into it):

```
Host i-*
    User ubuntu
    ProxyCommand env PATH="/path/to/infra/.session-manager-plugin:$PATH" aws ssm start-session --target %h --document-name AWS-StartSSHSession --parameters portNumber=%p --region us-east-1
```

and then run

```bash
git:mg/gpu $ ssh -i ec2_ubuntu.pem i-0123456789abcdef0
```

where `i-0123456789abcdef0` is the "Instance ID" of the instance, and `ec2_ubuntu.pem` is the key that Packer writes in
debug mode, named after the `source` in the `.pkr.hcl` file.

### Debugging CE on the remote packer instance

If you want to test out CE running on the in-progress packer image, once the install is done but before it shuts down,
log in with something like:

```bash
git:mg/gpu $ ssh -i ec2_ubuntu.pem i-0123456789abcdef0 -L10240:127.0.0.1:80
i-0123456789abcdef0: $ sudo service compiler-explorer start
```

that is, forward local port 10240 to the remote port 80, and then start the service. You can then play around with the
remote CE on localhost:10240

To make it run in a different environment, you'll need to hack the `/infra/start-support.sh` to override the ENV it
picks up from AWS node config. Edit the ENV directly, and then restart the service.
