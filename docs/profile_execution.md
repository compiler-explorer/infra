# Profile execution environments

`profileprod` and `profilestaging` are dedicated hosts that run Google Benchmark executions for the
other Linux environments (compiler-explorer/compiler-explorer#9731). Benchmarks are only worth
anything on a quiet machine that is the same every time, which a shared compile host is not.

They work like the AArch64 execution environments (see `aarch64_execution_workflow.md`): a
compiling instance builds the binary, uploads it, and queues an execution request; a profile host
pops it, runs it and sends the result back over the events websocket. There are no compilers on
these hosts.

## What runs where

| Caller | Queue | Worker environment |
|---|---|---|
| prod, beta | `prod-execqueue-amd64-linux-profile.fifo` | profileprod |
| staging | `staging-execqueue-amd64-linux-profile.fifo` | profilestaging |

beta shares prod's queues, so beta's benchmarks run on profileprod.

Routing is set by `execqueue.benchmark_specialty=profile` in CE's
`compiler-explorer.amazon.properties`: any execution that uses the googlebenchmark runtime tool and
is built for linux amd64 or x86 goes to the `amd64-linux-profile` triple. If no profile host is
advertised for it, the user gets "No execution available"; the benchmark never falls back to
running locally. Unset the property and nothing is routed.

## Hosts

- c8i.xlarge with one thread per core (`cpu_options` in `terraform/lc.tf`), so no SMT sibling
  disturbs a run.
- profileprod: the first instance is on demand, the rest spot, max 4. profilestaging: spot only,
  max 2. Both scale on queue backlog like AArch64 (`terraform/profile-blue-green.tf`).
- One benchmark at a time per host (`execqueue.worker_threads=1`), and nsjail's half-CPU cgroup
  quota is lifted for them (`nsjail.extraArgs`), both in CE's `execution.profile*.properties`.
- Each environment has its own narrow IAM role (`CeProfileProdRole`, `CeProfileStagingRole`):
  pop its own queue, read executables from the cache, write the temp cache, read only its three
  startup SSM parameters, plus Session Manager access.
- `init/site-profileprod.sh` / `site-profilestaging.sh` copy `perf` to `/var/lib/ce-perf` with
  `cap_perfmon`, group `ce`, for later perf support. `perf_event_paranoid` stays at 4.
- SQS message retention is 60s. A worker also drops a message whose requester has stopped
  waiting, so a host that falls behind doesn't spend its time on abandoned benchmarks.

## Deploying

`release.yml`'s prod release does not deploy profileprod. Deploy it **first**, with the same
build, from admin:

```bash
ce --env profileprod blue-green deploy gh-xxxx
```

then release prod and beta as usual. A compile host that starts before the profile hosts are up
fails benchmarks until they are. profilestaging can be deployed (and shut down) with the
`release.yml` workflow, like staging.

## Known limits

- A remote execution waits `binaryExecTimeoutMs + 2500` ms in total (22.5s on amazon), queueing
  and download included.
- The compile thread that asked for a benchmark is held until the result arrives.
- Scale-up takes a few minutes (three one-minute alarm periods, then boot).
