# Threat model: Compiler Explorer infra

## What this repository is

The scripts and configuration that build, deploy and run Compiler Explorer (godbolt.org) on AWS. Most of it is
tooling run by maintainers (`bin/ce`, `bin/ce_install`), so its inputs are trusted. The parts below are the ones
that face untrusted input or that decide how untrusted code is contained in production.

## Where untrusted input enters

- **events-lambda/**: the WebSocket API that carries compilation and execution results between CE instances and
  the router (`events.compiler-explorer.com`). Connections, subscriptions and messages arrive over the internet.
  Which clients can connect, subscribe to a GUID or publish a result for one matters: a client that can read or
  inject another request's result affects other users.
- **lambda/**: small AWS Lambdas. `github_to_discord.py` receives GitHub webhooks (checked by HMAC signature);
  `stats.py` and `status.py` answer public HTTP requests from the load balancer, and
  `get_deployed_exe_version.py` and `get_remote_execution_archs.py` from the public API Gateway.
- **Compile node start-up (`init/`, `setup-*.sh`, `packer/`)**: these build and start the machines that run
  anonymous users' code. They set up the `/nosym/tmp` nosymfollow mount, nsjail, cgroups, the CEFS/squashfs
  compiler mounts (`bin/lib/cefs/`, `init/auto.cefs.sub`) and, on Windows, the outbound firewall allowlist in
  `init/start.ps1`. A mistake here weakens the sandbox for user code, so it is in scope even though the inputs are
  ours.
- **GitHub Actions workflows (`.github/workflows/`)**: anything that runs on pull requests from forks, takes
  issue or PR text as input, or holds secrets.
- **terraform/**: IAM roles, security groups, buckets and the load balancer rules. Overly broad permissions for
  the roles that compile nodes and the router run as (they run or handle untrusted code) are worth reporting.

## Trusted, or lower priority

- `bin/ce`, `bin/ce_install` and the YAML installables in `bin/yaml/` are run by maintainers on the admin node, with
  maintainer-written config. Crafted-config issues there are hygiene, not vulnerabilities.
- Compiler and library sources and download URLs in `bin/yaml/` are chosen by maintainers. Supply-chain trust in
  those upstreams is out of scope, but a download that is not checked when the YAML says it should be is in scope.
- `cost-reports/`, `mugs/` and `grafana/` are internal tooling.

## How to exercise it

- `make test` runs the Python tests (`bin/test/`, `lambda/`); `npm test --prefix events-lambda` runs the WebSocket
  Lambda tests. `bak_cleanup_test` fails when run as root, which is expected.
- `bin/ce_install --help` and `bin/ce --help` list the command-line tools. Most commands need AWS credentials,
  which the image does not have.

## Severity

- Critical: a way for an anonymous user's code to escape the sandbox or reach AWS credentials because of how a node
  is set up; reading or forging other users' results through the events WebSocket; running code in a workflow that
  holds secrets from a fork PR.
- High: IAM permissions that let a compromised compile node or router reach data or services beyond what it needs;
  secrets exposed in logs or artifacts.
- Medium: denial of service of the events WebSocket or Lambdas needing sustained traffic.
- Low: hygiene in maintainer-only tooling.
