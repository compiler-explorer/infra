# clangd hosts

These hosts serve clangd over WebSockets to the editor, using the service in `ce-clangd`. Every connection gets its own
worker process and its own clangd in its own nsjail. When the connection ends, both are gone.

Two rules come before everything else:

- One user must never be able to reach another user's code.
- clangd never runs on a machine that does normal Compiler Explorer compiles, in any environment, not even for a test.
  The image has no Compiler Explorer in it, and `check-host.sh` refuses to start if it finds any.

## What protects users from each other

| Layer | What it does | Where |
| --- | --- | --- |
| Process | One worker and one clangd per connection, never reused | `ce-clangd` |
| nsjail | Own namespaces, no network, only the chosen compiler and libraries mounted, 1.25 GB, 128 processes | `etc/nsjail/clangd.cfg` in the release |
| AppArmor | nsjail can run only clangd. clangd can run nothing, make no sockets, namespaces or mounts, and write only to the jail's `/tmp` | `init/clangd/nsjail.apparmor` |
| systemd | Own user, no capabilities, read-only filesystem, system-call filter, a memory limit on the whole | `init/clangd/ce-clangd.service` |
| Firewall | The service can answer connections but not open any, so code can't be sent elsewhere | `init/clangd/nftables.conf` |
| Kernel settings | No ptrace, io_uring, unprivileged BPF or core dumps | `init/clangd/sysctl.conf` |
| AWS | The role can only run the Session Manager agent. No SSH, no key | `terraform/clangd.tf` |
| Network | Own subnets with no route to the internet and no public addresses. In: only the load balancer. Out: only EFS, Session Manager and one S3 prefix | `terraform/clangd-network.tf` |

`check-host.sh` checks the machine and `start.sh` checks a real jail before every start. If any protection is missing
the service does not start, so the load balancer sends it nobody.

The compiler list is fetched by a separate unit, `ce-clangd-catalogue`, under another user. The service can read the
list but not change it. The hosts can't reach godbolt.org, so a blue-green deploy of prod writes the list to
`s3://compiler-explorer/public/clangd/`, and the hosts look there every ten minutes. The compilers come from the
discovery file of that release and the libraries from its `c++.amazon.properties`, so a new library setting in Compiler
Explorer that clangd needs has to be added to `bin/lib/clangd_catalogue.py` as well. The names there end in two spaces
instead of `++`, because that is how S3 reads the address the hosts ask for. If this fails, the deploy goes on with a
warning and the hosts keep the previous list. A rollback leaves the list alone: the newer one still works. `ce clangd
publish-catalogue` writes it by hand, for any release with `--version`.

Session Manager works through private endpoints, which only exist while one of the two image settings is filled in. They
have no private DNS, because that would change how every other machine in the VPC reaches AWS. The hosts get the names of
the endpoints through their user data instead. The endpoints are in one availability zone: if it fails, clangd keeps
working but nobody can log in to a host.

## What is left

- All sessions on a host share its kernel. A kernel exploit from inside a jail would get past all of the above. Only a
  virtual machine per user would remove that.
- `nsjail` leaves an empty cgroup behind if it is killed with SIGKILL. They are removed when the service restarts.

## Building the image

1. Get a release tarball from `ce-clangd` (`scripts/make-release.sh`) and put its SHA-256 in `clangd-release.sha256`.
2. Push the branch: the build clones it.
3. `make packer-clangd RELEASE=/path/to/ce-clangd-x.y.z.tar.gz EXTRA_ARGS="-var BRANCH=my-branch"`
4. Before the first host starts, run `ce clangd publish-catalogue` once. A host without a list does not start.
5. Use the image as in steps 4 to 6 of "Upgrading clangd". While both image settings are empty there are no instances.

There is no way to update a running host. Kernel and package updates, releases and changes to `init/clangd` all need a
new image.

`NODE_VERSION` in `setup-clangd.sh` has a checksum next to it. Change both when `node-version` changes; a test checks
that they agree.

## Upgrading clangd

Every host uses one clangd for all compilers, from `/opt/compiler-explorer/clang-<version>` on EFS. The version is the
`CLANGD` line in `init/clangd/ce-clangd.env`. It is part of the image, so an image is always tested and rolled back
together with its clangd, and installing a new clang on EFS changes nothing here by itself.

1. Install the new clang on EFS as usual.
2. In `ce-clangd`, run the tests against that installation:
   `npm run build && CLANGD=/opt/compiler-explorer/clang-<version>/bin/clangd npx vitest run`
3. Change the `CLANGD` line and build an image.
4. Put the image in `clangd_test_image_id` in `terraform/clangd.tf` and apply. That starts one host on its own that the
   load balancer never sends users to. Check it, including that Session Manager works, that `ce-clangd-catalogue` gets the
   list and that `curl -m 5 https://godbolt.org` fails. Then empty the setting again.
5. Put the image in `clangd_image_id` in `terraform/clangd-route.tf` and apply. New hosts now use it. Running hosts
   stay as they are.
6. Replace the running hosts one at a time, with a pause after each:

       aws autoscaling start-instance-refresh --auto-scaling-group-name clangd \
         --preferences '{"MinHealthyPercentage": 100, "MaxHealthyPercentage": 110, "InstanceWarmup": 300}'

A new host is in service before an old one leaves, and an old host leaves the load balancer before it is shut down, so
nobody is sent to a host that is stopping. Its sessions do end, and the editor reconnects by itself. The pause matters
because all of a host's users come back at about the same time, and a host starts only four sessions at once.

To go back, use the previous image in step 5 and repeat step 6. So keep the previous image until the new one has proved
itself, and keep the old clang on EFS for as long as any host or image we might go back to uses it. A host whose clangd
is missing does not start.

## Looking at a host

    aws ssm start-session --target INSTANCE_ID
    sudo journalctl -u ce-clangd -u ce-clangd-catalogue
    curl -s localhost:10261

Neither logs nor metrics have anything of users' code in them. Never run clangd by hand on users' input, and never
attach a debugger to a session.
