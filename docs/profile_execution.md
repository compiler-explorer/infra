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
is built for linux amd64 or x86 goes to the `amd64-linux-profile` triple. The benchmark never falls
back to running locally:

- If the triple is missing from the environment's remote execution archs table (read once, when the
  compile host starts), the user gets "No execution available".
- Terraform always creates that row, so the usual failure is different: if no profile host is
  running, the benchmark sits on the queue, the caller waits out its whole wait (see below) and the user gets a
  timeout.

Unset the property and nothing is routed.

## Hosts

- c8i.xlarge with one thread per core (`cpu_options` in `terraform/lc.tf`), so no SMT sibling
  disturbs a run.
- profileprod: the first instance is on demand, the rest spot, max 4. profilestaging: spot only,
  max 2. Both scale like AArch64, by target tracking on queue backlog per in-service host, but with a
  target of 1 rather than 3 (`terraform/profile-blue-green.tf`). A deploy sets the minimum to 1. An
  empty group never scales itself up: only a deploy starts the first host.
- One benchmark at a time per host (`execqueue.worker_threads=1` in CE's
  `compiler-explorer.profile*.properties`), and nsjail's half-CPU cgroup quota is lifted
  (`nsjail.extraArgs.sandbox=--cgroup_cpu_ms_per_sec=0` in `execution.profile*.properties`).
- Each environment has its own narrow IAM role (`CeProfileProdRole`, `CeProfileStagingRole`):
  pop its own queue, read executables from the cache, write the temp cache, read only its three
  startup SSM parameters, plus Session Manager, the CloudWatch agent and the usual boot-time S3
  reads. Hosts use their own `profile-worker-sg` security group, with SSH only from admin.
- `site-profileprod.sh` / `site-profilestaging.sh` source `site-profile-common.sh`, which copies `perf`
  to `/var/lib/ce-perf` with `cap_perfmon`, group `ce`, copies the tracefs files perf needs, and adds
  `ubuntu` to that group. `perf_event_paranoid` stays at 4.
- Hardware counters are matched to benchmarks by the times at which Google Benchmark's timer ran. The library
  doesn't report those, so `after_stage_script` in `libraries.yaml` patches it to add them to its JSON output
  (`bin/resources/googlebenchmark_ce_timed_stretches*`). A version without the patch has no hardware counters.
  If an upstream change stops the trunk patch from applying, trunk stops being installed and built until the
  patch is updated.
  Installs and builds are skipped while the upstream version is unchanged, so a change to the patch needs
  `ce_install install --force`, and then `lin-lib-build.yaml` with `compiler=forceall`.
- SQS message retention covers the caller's whole wait (see below). A worker also drops
  a message whose requester has stopped waiting, so a host that falls behind doesn't spend its time on
  abandoned benchmarks.
- CE hosts may read the queue's depth, and turn benchmarks away while `benchmarkMaxQueued` are waiting.

## Deploying

profileprod only needs a new build when a change affects how executions run (the execution worker,
nsjail, the execution properties), not with every release. Deploying prod does not deploy
profileprod, and `release.yml` can deploy neither. When it does need one, deploy profileprod
**first**, by hand on admin:

```bash
ce --env profileprod blue-green deploy gh-xxxx
```

then deploy prod and beta as usual. Prod and beta send benchmarks to profileprod whenever they run a
build with `benchmark_specialty=profile`, and if no profileprod host is running each benchmark
times out after its whole wait, so it must always have one.

Both colours poll the same queue, so the old colour keeps running benchmarks (on the old build)
until it is emptied. Once prod is out:

```bash
ce --env profileprod blue-green cleanup
```

profilestaging can be deployed, shut down and cleaned up with the `release.yml` workflow, like
staging.

## Known limits

- A benchmark waits `benchmarkQueueWaitMs + benchmarkExecTimeoutMs + 2500` ms in total, measured from when it was queued. The message carries both values, and the worker trims a
  run that was picked up late to the time left, so a benchmark picked up within its queue allowance
  gets its whole run.
- Scale-up takes a few minutes (three one-minute alarm periods, then boot).
