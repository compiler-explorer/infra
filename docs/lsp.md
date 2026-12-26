# LSP hosts

These hosts run language servers for the editor and serve them over WebSockets, using the service in `ce-lsp`. For now
that is only clangd, for C++, at `/lsp/c++/ws`. Another language would get a path of its own, and machines of its own named
after its server, as `lsp-clangd` is. Whatever they would share is named `lsp`.

Every connection gets its own worker process and its own clangd in its own nsjail. When the connection ends, both are
gone.

Two rules come before everything else:

- One user must never be able to reach another user's code.
- clangd never runs on a machine that does normal Compiler Explorer compiles, in any environment, not even for a test.
  The image has no Compiler Explorer in it, and `check-host.sh` refuses to start if it finds any.

## What protects users from each other

| Layer | What it does | Where |
| --- | --- | --- |
| Process | One worker and one clangd per connection, never reused | `ce-lsp` |
| nsjail | Own namespaces, no network, only the chosen compiler and libraries mounted, 1.25 GB, 320 processes and threads | `etc/nsjail/clangd.cfg` in the release |
| AppArmor | nsjail can run only clangd. clangd can run nothing, make no sockets, namespaces or mounts, and write only to the jail's `/tmp` | `init/lsp/nsjail.apparmor` |
| systemd | Own user, no capabilities, read-only filesystem, system-call filter, a memory limit on the whole | `init/lsp/ce-lsp.service` |
| Firewall | The service can answer connections but not open any, so code can't be sent elsewhere | `init/lsp/nftables.conf` |
| Kernel settings | The same as on compile nodes, and no ptrace | `init/lsp/sysctl.conf` |
| AWS | The hosts have no IAM role, so there are no credentials to steal. See "No IAM role" | `terraform/lsp.tf` |
| Network | Own subnets with no route to the internet and no public addresses. In: only the load balancer, and SSH from the admin node. Out: only EFS and one S3 prefix | `terraform/lsp-network.tf` |

`check-host.sh` checks the machine and `start.sh` checks a real jail before every start. If any protection is missing
the service does not start, so the load balancer sends it nobody.

The compiler list is fetched by a separate unit, `ce-lsp-catalogue`, under another user. The service can read the
list but not change it. The hosts can't reach godbolt.org, so a blue-green deploy of prod writes the list to
`s3://compiler-explorer/public/lsp/`, and the hosts look there every ten minutes. The compilers come from the
discovery file of that release and the libraries from its `c++.amazon.properties`, so a new library setting in Compiler
Explorer that clangd needs has to be added to `bin/lib/lsp_catalogue.py` as well. The names there end in two spaces
instead of `++`, because that is how S3 reads the address the hosts ask for. If this fails, the deploy goes on with a
warning and the hosts keep the previous list. A rollback leaves the list alone: the newer one still works. `ce lsp
publish-catalogue` writes it by hand, for any release with `--version`. With `--output DIR` it saves the same two files in
a directory and uploads nothing, to look at them or test with them first.

Logging in works as on compile nodes: over SSH, from the admin node. Unlike those, the hosts send nothing to Papertrail or
Grafana, which they can't reach without a public address. Logs and metrics are only on the host, and are gone when it is
replaced.

## No IAM role

Other Compiler Explorer hosts have an instance profile. These have none, on purpose: they run clangd on whatever users
type, and someone who got out of a jail would find no AWS credentials on the host. Nothing on them needs any:

| Needs | How it gets it without a role |
| --- | --- |
| Compiler and library list | Reads it without logging in: `ce lsp publish-catalogue` and the prod deploy make the files public (`public-read`) when they upload them |
| clangd, compilers and libraries | Mounts EFS over the network, which the security groups allow |
| The admin node's SSH key | Put in while the image is built. The build machine has the `XaniaBlog` profile, as for our other images, but hosts started from the image don't get it |
| Writing the list to S3 | Not done here, but by the prod deploy or whoever runs `ce lsp publish-catalogue`, with their own credentials |

So `terraform/lsp.tf` leaves out `iam_instance_profile`. If a host ever does need AWS access, give it a role of its
own with only that permission. Don't use `CompilerExplorerRole`, which can do much more. The S3 endpoint and the
security group only let the list and EFS through, so those would have to change as well.

## What is left

- All sessions on a host share its kernel. A kernel exploit from inside a jail would get past all of the above. Only a
  virtual machine per user would remove that.
- `nsjail` leaves an empty cgroup behind if it is killed with SIGKILL. They are removed when the service restarts.

## Building the image

1. Get a release tarball from `ce-lsp` (`scripts/make-release.sh`) and put its SHA-256 in `lsp-release.sha256`.
2. Push the branch: the build clones it.
3. `make packer-lsp RELEASE=/path/to/ce-lsp-x.y.z.tar.gz EXTRA_ARGS="-var BRANCH=my-branch"`
4. Before the first host starts, run `ce lsp publish-catalogue` once. A host without a list does not start.
5. Use the image as in steps 4 to 6 of "Upgrading clangd".

There is no way to update a running host. Kernel and package updates, releases and changes to `init/lsp` all need a
new image.

`NODE_VERSION` in `setup-lsp.sh` has a checksum next to it. Change both when `node-version` changes; a test checks
that they agree.

## Upgrading clangd

Steps 5 and 6 are for later: `lsp_image_id` and the `lsp-clangd` auto-scaling group come with the route from godbolt.org,
which isn't in this repository yet. Until then there is only the test host of step 4.

Every host uses one clangd for all compilers, from `/opt/compiler-explorer/clang-<version>` on EFS. The version is the
`CLANGD` line in `init/lsp/ce-lsp.env`. It is part of the image, so an image is always tested and rolled back
together with its clangd, and installing a new clang on EFS changes nothing here by itself.

1. Install the new clang on EFS as usual.
2. In `ce-lsp`, run the tests against that installation:
   `npm run build && CLANGD=/opt/compiler-explorer/clang-<version>/bin/clangd npx vitest run`
3. Change the `CLANGD` line and build an image.
4. Put the image in `lsp_test_image_id` in `terraform/lsp.tf` and apply. That starts one host on its own that the
   load balancer never sends users to. Check it, including that SSH from the admin node works, that `ce-lsp-catalogue` gets the
   list and that `curl -m 5 https://godbolt.org` fails. Then empty the setting again.
5. Put the image in `lsp_image_id` in `terraform/lc.tf` and apply. New hosts now use it. Running hosts
   stay as they are.
6. Replace the running hosts one at a time, with a pause after each:

       aws autoscaling start-instance-refresh --auto-scaling-group-name lsp-clangd \
         --preferences '{"MinHealthyPercentage": 100, "MaxHealthyPercentage": 110, "InstanceWarmup": 300}'

A new host is in service before an old one leaves, and an old host leaves the load balancer before it is shut down, so
nobody is sent to a host that is stopping. Its sessions do end, and the editor reconnects by itself. The pause matters
because all of a host's users come back at about the same time, and a host starts only four sessions at once.

To go back, use the previous image in step 5 and repeat step 6. So keep the previous image until the new one has proved
itself, and keep the old clang on EFS for as long as any host or image we might go back to uses it. A host whose clangd
is missing does not start.

## Looking at a host

From the admin node:

    ssh ubuntu@PRIVATE_IP
    sudo journalctl -u ce-lsp -u ce-lsp-catalogue
    curl -s localhost:10261

Neither logs nor metrics have anything of users' code in them. Never run clangd by hand on users' input, and never
attach a debugger to a session.
