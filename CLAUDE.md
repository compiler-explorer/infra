# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Communication

When writing, especially PRs and commit messages:
- Avoid emojis
- Avoid "LLM tells", for example:
 - Don't use bullet items with `**Heading** - description`, unless it's _absolutely required for emphasis_
 - Avoid cliches
- Be terse but informative

## Build/Test/Lint Commands

- Setup environment: `make ce`
- Run all tests: `make test`
- Run a single test: `uv run pytest bin/test/path_to_test.py::TestClass::test_method -v`
- Run static checks: `make static-checks`
- Check code style/linting: `make pre-commit`
- Install pre-commit hooks: `make install-pre-commit`
- Build lambda package: `make lambda-package`
- Build events lambda package: `make events-lambda-package`
- **NEVER USE THE SYSTEM PYTHON** - always use `uv` to invoke python or pytest or to run experiments with python syntax

## Documentation

This repository has extensive documentation in the `docs/` directory. Before making changes to a subsystem, read the relevant documentation first. Existing CLI commands, library configuration, and infrastructure patterns are already documented -- don't reinvent or guess at behavior that's written down.

## Important Workflow Requirements

- ALWAYS run pre-commit hooks before committing: `make pre-commit`
- The hooks will run tests and lint checks, and will fail the commit if there are any issues. You will need to `git add` those changed files
- Failing to run pre-commit hooks may result in style issues and commit failures
- For comprehensive validation, run `make static-checks` before committing (includes all linting and type checking)
- If static checks fail, fix the issues before committing to avoid CI failures
- **Critical**: After fixing any issues, run `make static-checks` AGAIN. Repeat until it passes completely. Only commit when `make static-checks` runs with zero errors.
- If a python lint fails **DO NOT DISABLE IT**. The lint rules are there for a reason. You **MUST NOT** override them with `noqa` or similar. If you have no choice **YOU MUST GET EXPLICIT APPROVAL FROM THE USER**.

### Correct Commit Workflow

1. Make changes
2. Run `make static-checks`
3. If it fails, fix the issues
4. Run `make static-checks` again (fixes might introduce new issues or be auto-formatted)
5. Repeat steps 3-4 until `make static-checks` passes completely
6. Only then create the commit

### Git Best Practices

- Do not use `git push --force` or `git commit --amend` unless explicitly asked
- Make regular commits for fixes rather than rewriting history

## Code Style Guidelines

- Python formatting: ruff with 120 char line length
- Use type hints for Python code (mypy for validation)
  - Use modern Python 3.9+ typing syntax: `list[str]`, `dict[str, Any]`, `str | None` instead of `Optional[str]`
  - Only import `Any` from `typing` module when needed; use built-in types otherwise
  - Union types: use `X | Y` syntax instead of `Union[X, Y]`
- Follow shell best practices (shellcheck enforced)
- No unused imports or variables (ruff enforced)
- Error handling: Use appropriate error classes and logging
- Write unit tests for new functionality (required for all new code)
- Design code to be testable: prefer pure functions and clear interfaces
- Documentation: Comments should explain "why", not "what" unless non-obvious
- Don't add comments above self-documenting code
- Maintain backwards compatibility with existing scripts
- For AWS resources, follow terraform best practices
- Never call functions within f-strings: create a variable first, then use it in the f-string
- Never use nested functions - always use class methods or module-level functions instead
- **When making a change based on feedback, search for similar patterns in the codebase** - if someone suggests a change that makes sense, check for other locations where the same improvement should be applied

## Terraform Guidelines

- When changing terraform .tf files, always run `terraform fmt` and `terraform validate` before committing (from the terraform directory)
- There are two roots: `terraform/` (AWS) and `terraform/grafana/` (Grafana Cloud: alert rules, contact points, dashboards; separate state). See `docs/grafana_terraform.md` before touching the latter
- Some more sensitive configuration lives in a private sister repository, `compiler-explorer/ce-security`, with
  its own terraform roots and state (for example the SSO users behind `terraform/sso.tf`). If something seems to be
  missing from this repository's terraform, look there before concluding it is unmanaged

## Testing Guidelines

- Tests are in `bin/test` and `lambda` directories with `_test.py` suffix
- Run tests with `make test` or `uv run pytest path/to/test.py`
- Test both success and error cases
- Mock external dependencies when appropriate
- **Always write tests for new functionality** - prefer testable code design
- Use pytest framework with descriptive test function names (e.g., `test_function_name_scenario`)
- Test files should import from `lib` modules directly
- Use `pytest.raises()` for exception testing with message matching
- Include both happy path and edge case scenarios
- Follow existing test patterns: simple functions, clear assertions, good docstrings

## Infrastructure Notes

This repository contains scripts and infrastructure configurations for Compiler Explorer.
Files in `/opt/compiler-explorer` are the target installation location.

## SQS Message Overflow to S3

The CE Router system supports automatic overflow of large compilation requests to S3 when they exceed SQS message size limits.

### Configuration

- **S3 Bucket**: `temp-storage.godbolt.org` (shared across all environments)
- **Message Storage**: Path pattern `sqs-overflow/{environment}/{timestamp}/{guid}.json`
- **Automatic Cleanup**: Messages deleted after `temp_storage_retention_days` (`terraform/variables_temp_storage.tf`)
- **Server-side Encryption**: AES256 encryption enabled

### Environment Variables

ce-router reads these (each also has a command-line flag). Nothing sets them today, so the defaults apply:

- `SQS_MAX_MESSAGE_SIZE`: Maximum message size before overflow, in bytes (default: 262144)
- `S3_OVERFLOW_BUCKET`: S3 bucket name (default: temp-storage.godbolt.org)
- `S3_OVERFLOW_KEY_PREFIX`: S3 key prefix (default: sqs-overflow/)

### IAM Permissions

`terraform/temp_storage.tf` gives the CE Router instances (which write overflow messages) and the Linux and Windows CE
instances (which read them) access to that prefix.

## Instance Management

The `ce instances` command group provides functionality to manage CE instances:

### Available Commands

- **`ce instances isolate`** - Isolate an instance for investigation
  - Enables stop and termination protection on the EC2 instance
  - Puts instance into standby mode (removes from ASG rotation)
  - Deregisters from load balancer (stops serving traffic)
  - Instance remains accessible via SSH for debugging
  - Instance appears in `ce instances status` as "Isolated"
  - Example: `ce --env staging instances isolate`

- **`ce instances terminate-isolated`** - Terminate an isolated instance
  - Only works on instances in Standby state
  - Removes stop and termination protection
  - Terminates the instance (ASG will automatically replace it)
  - Example: `ce --env staging instances terminate-isolated`

- **`ce instances status`** - Show all instances including isolated ones
  - Shows active instances registered with load balancer
  - Shows isolated instances in Standby state
  - Example: `ce --env prod instances status`

- **`ce instances restart`** - Rolling restart of all instances
- **`ce instances restart_one`** - Restart a single instance
- **`ce instances login`** - SSH into an instance
- **`ce instances exec_all`** - Execute command on all instances

### Isolation Use Cases

Use instance isolation when you need to:
- Debug production issues without affecting traffic
- Investigate memory leaks or performance problems
- Analyze core dumps or logs
- Test fixes before applying to all instances

## GPU Runner Management

The `ce gpu-runner` command group manages the GPU runner instance (CEGPURunner, g4dn.xlarge) used for GPU compiler discovery:

- **`ce gpu-runner start`** - Start the GPU runner, wait for SSH and boot completion
- **`ce gpu-runner stop`** - Stop the GPU runner instance
- **`ce gpu-runner status`** - Show instance state
- **`ce gpu-runner login`** - SSH into the GPU runner
- **`ce gpu-runner exec REMOTE_CMD`** - Execute a command on the GPU runner
- **`ce gpu-runner pull`** - Git pull infra on the GPU runner
- **`ce gpu-runner discovery`** - Run compiler discovery on the GPU runner
- **`ce gpu-runner uploaddiscovery gpu VERSION`** - Download, validate, and upload discovery JSON to S3

## Windows Runner Management

The `ce win-runner` command group manages the Windows runner instance (CEWinRunner, m6i.large) used for Windows compiler discovery:

- **`ce win-runner start`** - Start the Windows runner, wait for SSH and boot completion
- **`ce win-runner stop`** - Stop the Windows runner instance
- **`ce win-runner status`** - Show instance state
- **`ce win-runner login`** - SSH into the Windows runner
- **`ce win-runner exec REMOTE_CMD`** - Execute a command on the Windows runner
- **`ce win-runner discovery`** - Run compiler discovery on the Windows runner
- **`ce win-runner uploaddiscovery winprod|winstaging VERSION`** - Download, validate, and upload discovery JSON to S3
- **`ce win-runner promote VERSION`** - Copy a winstaging discovery to winprod

There is deliberately no `pull`: `init/start.ps1` blocks outbound traffic to everything but a pinned allowlist, so github is unreachable on a running instance. Restart it to pick up infra changes.

Remote commands run through a PowerShell, and `exec_remote` joins arguments with POSIX quoting, so anything containing spaces or quotes arrives mangled. Keep every argument a bare word.

See `docs/windows_architecture.md` for how discovery fits into a Windows deployment.

## CLI Architecture

The CLI system (`bin/ce`) uses Click framework with a modular command structure:

- **Entry point**: `bin/ce` (shell script) → `bin/lib/ce.py` (Python entry)
- **Main CLI**: `bin/lib/cli/cli.py` defines the root `ce` group, and `bin/lib/cli/__init__.py` imports all command modules. (`bin/ce_install` is a separate CLI, in `bin/lib/ce_install.py`)
- **Command modules**: Located in `bin/lib/cli/` directory
  - Each module defines commands using `@cli.command()` or command groups using `@cli.group()`
  - Commands are auto-discovered by importing all Python files in the CLI directory
  - Example: `environment.py` defines `ce environment refresh`, `ce environment status`, etc.

### Adding New CLI Commands

1. Create a new file in `bin/lib/cli/` or add to an existing module
2. Import the CLI object: `from lib.cli import cli`
3. Define commands using decorators:
   ```python
   @cli.command()
   @click.option("--flag", help="Description")
   @click.pass_obj
   def my_command(cfg: Config, flag: str):
       """Command description."""
       # Implementation
   ```
4. For grouped commands:
   ```python
   @cli.group()
   def mygroup():
       """Group description."""

   @mygroup.command()
   def subcommand():
       """Subcommand description."""
   ```

## Admin Instance

The admin instance runs fish as its default shell, so `ce` is not in its path. Use the full path when running commands remotely:

```bash
bin/ce admin exec /home/ubuntu/infra/bin/ce conan restart
```

`ce admin run '<command>'` does the same without ssh, and logs the command and its output. An AI agent's command waits until a maintainer presses Approve on Discord; read `docs/admin_run.md` first.

Compiler installs on the admin node need sudo (`sudo ./bin/ce_install install ...`); see `docs/installing_compilers.md`.

After restarting the conan proxy, wait ~10 seconds before making requests to it -- it returns 502 while starting up.

## GitHub Workflow Integration

The `ce workflows` command group provides functionality to trigger GitHub Actions workflows:

### Available Commands

- **`ce workflows run-discovery BUILDNUMBER`** - Trigger compiler discovery workflow in infra repo
  - Uses defaults: staging environment, main branch
  - Override with `--environment`, `--branch`, `--skip-remote-checks`
  - Use `--wait` to wait for workflow completion
  - Never run it for prod: a prod deploy copies staging's discovery (`--promote-discovery`)
  - Example: `ce workflows run-discovery gh-12345 --wait`

- **`ce workflows run-gpu-discovery BUILDNUMBER`** - Trigger GPU compiler discovery workflow in infra repo
  - Always targets the GPU environment
  - Override with `--branch`
  - Use `--wait` to wait for workflow completion
  - Example: `ce workflows run-gpu-discovery gh-12345 --wait`

- **`ce workflows deploy-win BUILDNUMBER`** - Build the Windows package of a build, in the main compiler-explorer repo. Deploying it comes afterwards: see `docs/windows_architecture.md`
  - Use `--wait` to wait for workflow completion
  - Example: `ce workflows deploy-win gh-12345 --wait`

- **`ce workflows run REPO WORKFLOW [OPTIONS]`** - Generic workflow trigger for any CE repository
  - Pass parameters with `-f name=value` or `--field name=value`
  - Use `--wait` to wait for workflow completion
  - Example: `ce workflows run compiler-explorer deploy-win.yml -f buildnumber=gh-12345 --wait`

- **`ce workflows dispatch REPO WORKFLOW`** - Start a workflow on main as the compiler-explorer-bot GitHub App
  - Needs no gh login, only the app credentials in SSM
  - `crontab.admin` uses it to start our scheduled workflows on time, since GitHub's `schedule` trigger fires hours late (#2859)
  - Example: `ce workflows dispatch infra consolidate.yml`

- **`ce workflows report-failures`** - Post to Discord any runs started by our bots that failed in the last day
  - `crontab.admin` runs it daily, because GitHub tells nobody when a bot's run fails; it posts nothing if nothing failed
  - Use `--dry-run` to print the message instead

Jobs that run directly from the admin crontabs go through `bin/cron_job`, which posts to the same Discord channel if one
fails. `ce admin log --since 1d --no-follow` shows the end of its output, and all of it is in `~/cron-logs` on the admin
node (`/root/cron-logs` for root's jobs).

- **`ce workflows list`** - List available workflows across repositories

The admin node's GitHub Actions runner takes one job at a time, so a dispatched discovery
queues behind whatever holds it -- the nightly compiler install can hold it for hours.
`./run-discovery.sh BUILDNUMBER` runs the same sequence directly from the admin node
instead. It refuses to start if the runner instance is already up, since that usually
means a discovery is already in flight, and it stops the instance on the way out however
it exits.

- **`ce workflows status [OPTIONS]`** - Show recent workflow run status
  - By default shows both infra and compiler-explorer repositories
  - Filter by `--repo` to show specific repository, `--workflow`, `--status`, `--branch`
  - Limit results with `--limit` (default: 10)
  - Examples:
    - `ce workflows status` (shows both repos)
    - `ce workflows status --repo infra --workflow compiler-discovery.yml`
    - `ce workflows status --status in_progress`

- **`ce workflows watch RUN_ID [OPTIONS]`** - View details of a specific workflow run
  - Use `--repo` to specify repository (default: infra)
  - Use `--job` to view specific job within the run
  - Use `--web` to open run in browser
  - Example: `ce workflows watch 15778532626 --web`

All workflow trigger commands support `--dry-run` to preview the `gh` command without executing it.

## CE Router Management

The `ce ce-router` command group provides instance management and emergency routing
controls for the CE Router system:

### Available Commands

- **`ce ce-router instances`** - Show ASG capacity and per-instance health
  - Lists desired/min/max capacity, each instance's state and lifecycle, and target group health
  - Example: `ce --env prod ce-router instances`

- **`ce ce-router healthcheck`** - Query `/healthcheck` on each instance's private IP
  - Example: `ce --env prod ce-router healthcheck`

- **`ce ce-router scale DESIRED_CAPACITY`** - Manually scale the ASG
  - Example: `ce --env prod ce-router scale 4`

- **`ce ce-router login`** - SSH into a CE Router instance
  - Use `--instance-id` to pick one; otherwise the first available is used

- **`ce ce-router restart`** - Restart the `ce-router` service on all instances
  - Note this briefly interrupts service on single-instance environments (beta, staging)
  - The restart installs the latest GitHub release; the command waits for each router to report healthy, then shows the installed version and flags any router not on the latest release, exiting with an error unless every router is healthy, connected and on that release. It does nothing if it can't look that release up
  - For staging and beta, the "Release operations" workflow (`release.yml`) does it with the action `router-restart`; never restart prod's routers, refresh them

- **`ce ce-router exec_all REMOTE_CMD`** - Execute commands on all CE Router instances
  - Runs the specified command on all CE Router instances in the current environment
  - Requires confirmation before execution
  - Example: `ce --env prod ce-router exec_all uptime`
  - Example: `ce --env prod ce-router exec_all cat /infra/.deploy/ce-router-version`

- **`ce ce-router version`** - Show installed CE Router version on all instances
  - Displays the version from `/infra/.deploy/ce-router-version` on each instance
  - Example: `ce --env prod ce-router version`

- **`ce ce-router refresh`** - Refresh CE Router instances with latest version
  - Performs a rolling instance refresh via AWS Auto Scaling Group
  - Launches new instances, waits for health checks, then terminates old instances
  - Maintains minimum healthy percentage during update (default: 75%)
  - Monitors progress and shows completion status
  - Use `--min-healthy-percent` to adjust safety threshold
  - Use `--skip-confirmation` to skip confirmation prompt
  - Example: `ce --env prod ce-router refresh`
  - Example: `ce --env prod ce-router refresh --min-healthy-percent 90`

- **`ce ce-router disable -e ENVIRONMENT`** - Disable CE Router ALB routing for an environment
  - Immediately stops routing compilation requests through CE Router
  - Requests then go straight to the environment's instances, within seconds
  - Environments: beta, staging, prod
  - Use `--skip-confirmation` to skip confirmation prompt
  - Example: `ce ce-router disable -e beta`

- **`ce ce-router enable -e ENVIRONMENT`** - Re-enable CE Router ALB routing for an environment
  - Restores routing of compilation requests through CE Router
  - Takes effect immediately after ALB rule modification
  - Use `--skip-confirmation` to skip confirmation prompt
  - Example: `ce ce-router enable -e beta`

- **`ce ce-router status`** - Show current status of CE Router ALB routing for every environment
  - Shows actual ALB listener rule state (not Terraform configuration)
  - Status indicators:
    - 🟢 ACTIVE: CE Router routing active
    - 🔴 DISABLED: requests go straight to the instances
    - 🟡 UNKNOWN: the rule's path patterns aren't recognised
  - Example: `ce ce-router status`

### Version Management

CE Router software is downloaded from GitHub releases on instance startup. The installed version is saved to `/infra/.deploy/ce-router-version`.

**Check installed version**:
```bash
ce --env prod ce-router exec_all cat /infra/.deploy/ce-router-version
```

**Check latest available version**:
```bash
ce --env prod ce-router exec_all "curl -s https://api.github.com/repos/compiler-explorer/ce-router/releases/latest | jq -r '.tag_name'"
```

**Update to latest version**:
```bash
ce --env prod ce-router refresh
```

This performs a rolling update, launching new instances with the latest CE Router version from GitHub releases, then terminating old instances once the new ones are healthy.

### Usage Scenarios

**Emergency Response**: Use the killswitch when the CE Routers are having problems:
```bash
# Disable CE Router routing for production
ce ce-router disable -e prod

# Check status across all environments
ce ce-router status

# Re-enable when issues are resolved
ce ce-router enable -e prod
```

### Technical Details

- Modifies ALB listener rules directly (bypasses Terraform)
- Changes take effect immediately without deployment
- Killswitch works by changing path patterns to never match
- Enable restores original path patterns for the environment

## Compiler Routing Management

The `ce compiler-routing` command group provides functionality to manage compiler-to-queue routing mappings in DynamoDB:

### Available Commands

- **`ce compiler-routing update [--env ENVIRONMENT]`** - Update compiler routing table for specified environment using live API data
  - Uses current environment if not specified
  - Use `--dry-run` to preview changes without making them
  - Use `--skip-confirmation` to skip confirmation prompt
  - Example: `ce --env prod compiler-routing update --dry-run`

- **`ce compiler-routing status`** - Show current compiler routing table statistics
  - Displays total compilers, environments, routing types, and queue distribution

- **`ce compiler-routing lookup COMPILER_ID`** - Look up routing assignment for a specific compiler
  - Shows environment, routing type (queue/url), and target (queue name or URL)
  - Uses current environment context
  - Example: `ce --env prod compiler-routing lookup gcc-trunk`

- **`ce compiler-routing validate [--env ENVIRONMENT]`** - Validate routing table consistency against live API data
  - Compares current table with live API data to identify needed changes
  - Validates specific environment or all environments
  - Example: `ce compiler-routing validate --env winprod`

- **`ce compiler-routing clear --env ENVIRONMENT`** - Clear routing entries for a specific environment
  - Removes all routing entries for the specified environment
  - Affected compilers fall back to default queue routing
  - Use `--skip-confirmation` to skip confirmation prompt
  - Example: `ce compiler-routing clear --env staging --skip-confirmation`


### Architecture Features

- **Environment Isolation**: Uses composite keys (e.g., `prod#gcc-trunk`) to prevent cross-environment conflicts
- **Hybrid Routing**: Supports both SQS queue routing and direct URL forwarding based on environment configuration
- **Multi-Environment Support**: Single DynamoDB table serves all environments (prod, staging, beta, winprod, etc.)

### Routing Strategies by Environment

- **Queue Environments**: prod, staging, beta, winprod, winstaging, wintest, gpu → Route to SQS queues. A row for a remote compiler names its environment in `queueEnvironment`, and the router uses that environment's active colour
- **URL Environments**: aarch64prod, aarch64staging, profileprod, profilestaging, runner → Forward directly to environment URLs

## Go Standard Library Management

### Automatic Building During Installation

When installing Go compilers using the `go` installer type (configured in `bin/yaml/go.yaml`), the standard library is automatically built during the staging phase:

- Default architectures: `linux/amd64`, `linux/arm`, `linux/arm64`
- Cache directory: `<go-installation>/cache`
- Marker files: one for each architecture, such as `.built_linux_amd64` (stored in cache directory)
- Controlled by YAML properties:
  - `build_stdlib: true/false` - Enable/disable automatic building (default: true)
  - `build_stdlib_archs: [...]` - List of architectures to build

### Architecture

- Standard library cache is stored in `cache` subdirectory of Go installation
- Per-architecture marker files track build status (e.g., `.built_linux_amd64`)
- Builds use Go's native `go build std` command with `GOCACHE` environment variable
- Builds are idempotent: existing builds are detected via marker files
- Core logic in `bin/lib/golang_stdlib.py`, installer in `bin/lib/installable/go.py`

## Usage Statistics and Athena

Compiler and library usage are already computed weekly (`ce compiler-stats update`, `ce library-stats update` in `crontab.admin`) and published as public CSVs:

- https://compiler-explorer.s3.amazonaws.com/public/compiler_usage.csv
- https://compiler-explorer.s3.amazonaws.com/public/library_usage.csv

Read these first; they need no credentials and conan.compiler-explorer.com renders them. Use Athena only for questions they cannot answer. AI agents query through the `molty` workgroup, which caps each query's scan and writes results under `athena-results/molty/`. Prefer `compile_stats`, which is partitioned by date, and always filter on its partition columns; `alb_logs`, `cloudfront_logs`, `cloudtrail_logs...` and `stats` are unpartitioned, so every query against them scans the whole prefix.

## AWS Integration Pattern

AWS clients are defined in `bin/lib/amazon.py` using lazy initialization:

```python
# Pattern for adding new AWS clients
from lib.amazon import LazyObjectWrapper, boto3

# Define lazy-loaded client
my_client = LazyObjectWrapper(lambda: boto3.client("service-name"))

# Use in code
my_client.some_method()  # Client is initialized on first use
```

### Key AWS Utilities

- **EC2/ASG**: `ec2`, `ec2_client`, `as_client` - for instance and auto-scaling management
- **S3**: `s3`, `s3_client`, `anon_s3_client` - for storage operations
- **ELB**: `elb_client` - for load balancer operations
- **DynamoDB**: `dynamodb_client` - for database operations
- **SSM**: `ssm_client` - for parameter store
- **CloudFront**: `cloudfront_client` - for CDN operations

### Common Patterns

- Configuration is passed via `Config` object containing environment (prod, beta, staging, etc.)
- Helper functions like `get_autoscaling_groups_for(cfg)` abstract common operations
- Error handling should use try/except with appropriate logging

## Testing Patterns

### Test Structure

- Test files mirror source structure: `bin/lib/foo.py` → `bin/test/foo_test.py`
- Use unittest.TestCase or plain pytest functions
- Mock AWS services and external dependencies

### Common Testing Patterns

1. **Mocking AWS Clients**:
   ```python
   @patch("lib.module.client_name")
   def test_function(self, mock_client):
       mock_client.method.return_value = {"key": "value"}
   ```

2. **Testing with Config**:
   ```python
   from lib.env import Config, Environment

   cfg = Config(env=Environment.PROD)
   ```

3. **Testing CLI Commands**:
   - Mock the underlying functions, not the Click command itself
   - Test the business logic separately from CLI parsing

4. **Common Assertions**:
   ```python
   # Check method was called
   mock_client.method.assert_called_once()
   mock_client.method.assert_called_with(param="value")

   # Check print output
   @patch("builtins.print")
   def test_output(self, mock_print):
       # ... code that prints ...
       print_calls = [call[0][0] for call in mock_print.call_args_list]
       assert any("expected text" in call for call in print_calls)
   ```

### Testing Best Practices

- Always test both success and failure cases
- Mock time-based operations for deterministic tests
- Use `pytest.raises()` for exception testing
- Keep tests focused and independent
- Name tests descriptively: `test_function_name_scenario`

## Environment Configuration

The codebase supports multiple environments defined in `lib/env.py`:
- `PROD`, `BETA`, `STAGING` - Main environments
- `GPU`, `GPU_RUNNER`, `RUNNER` - Specialized environments
- `WINPROD`, `WINSTAGING`, `WINTEST`, `WINRUNNER` - Windows environments
- `AARCH64PROD`, `AARCH64STAGING` - ARM environments
- `PROFILEPROD`, `PROFILESTAGING` - dedicated benchmark execution workers (c8i, one thread per core)

Each environment has properties like `keep_builds`, `is_windows`, `is_prod`, etc.

### Reaching an environment over HTTP

Environments are selected by path: beta is `https://godbolt.org/beta`, staging is
`https://godbolt.org/staging`. There are no per-environment hostnames --
`beta.godbolt.org` and `beta.compiler-explorer.com` return 200 but match no path
rule, so they silently serve prod. Check `/api/version` against
`ce --env <env> builds current` before trusting any result you got over HTTP.
See the Environment URLs section in `docs/aws_architecture_current.md`.

## Blue-Green Deployment Process

The blue-green deployment system includes automatic post-deployment steps that ensure the environment is fully configured.

### Deployment Steps

1. **Version Setting**: Updates the deployed version (if specified)
2. **Scale Up**: Scales the inactive ASG to target capacity
3. **Health Checks**: Waits for instances to be healthy
4. **Traffic Switch**: Switches load balancer traffic to new instances
5. **Scale Down Protection**: Resets ASG minimum sizes
6. **Compiler Routing Update**: Automatically updates the compiler routing table for the environment
7. **Router Cache Clear**: Invalidates the ce-router caches, last, so they cannot be refilled from the pre-switch active colour or the pre-update routing table. `rollback` does the same. A router that cannot be reached is reported loudly: its cache has no TTL, so it stays stale until cleared by hand or restarted
8. **GitHub Notifications**: Sends notifications for production deployments (when enabled)

### Compiler Routing Integration

After successful deployment, the system automatically runs `compiler-routing update` for the deployed environment:

- **Automatic**: No manual intervention required
- **Environment-specific**: Only updates routing for the deployed environment
- **Safe**: Deployment continues even if routing update fails (with warning)
- **Informative**: Shows count of added/updated/deleted routing entries

### Color-Specific Queue Routing

The blue-green deployment system uses color-specific SQS queues to prevent queue consumption overlap:

- **Instance Color Detection**: Instances automatically detect their color from EC2 instance tags (`Color` tag)
- **Startup Parameter Passing**: `init/start.sh` and `init/start.ps1` pass `--instance-color` to Node.js when color is detected
- **Queue Separation**: Blue instances consume from blue queues, green instances consume from green queues
- **Router**: ce-router sends requests to the active color's queue, which it reads from an SSM parameter

### GitHub Notification System

The deployment system includes GitHub notification functionality that automatically notifies PRs and issues when they go live in production.

#### How It Works

- **Production Only**: Notifications are only sent when deploying to production environment
- **Version Change Detection**: Only notifies when there's an actual version change between deployments
- **Commit Range**: Checks commits between the current deployed version and the target version
- **GitHub Integration**: Uses GitHub API to find PRs linked to commits and issues linked to PRs
- **Automatic Labeling**: Adds 'live' label and "This is now live" comment to relevant PRs/issues

### Configuration

**Set GitHub Token**: Store GitHub API token in SSM Parameter Store:
```bash
aws ssm put-parameter \
  --name "/compiler-explorer/githubAuthToken" \
  --value "ghp_your_token_here" \
  --type "SecureString"
```

**Token Permissions**: GitHub token needs `repo`, `issues`, and `pull_requests` scopes

### Usage Examples

```bash
# Deploy with default notification behavior (interactive prompt on prod)
ce --env prod blue-green deploy gh-15725

# Force notifications on
ce --env prod blue-green deploy gh-15725 --notify

# Force notifications off
ce --env prod blue-green deploy gh-15725 --no-notify

# Dry-run mode - see what would be notified without sending
ce --env prod blue-green deploy gh-15725 --dry-run-notify

# Check what notifications would be sent without deploying
ce --env prod blue-green deploy gh-15725 --check-notifications

# Skip confirmation prompts
ce --env prod blue-green deploy gh-15725 --skip-confirmation
```

### Interactive Prompts

When deploying to production, the system prompts:
```
Send 'now live' notifications to GitHub issues/PRs? [yes/dry-run/no] (yes):
```

- **yes**: Sends actual notifications
- **dry-run**: Shows what would be notified without sending
- **no**: Skips notifications entirely

## CE Install Filter System

The `ce_install` command supports a filter system to narrow down installables. Filter syntax and usage patterns are documented in `docs/filter-system.md`.

## Nightly Pruning

`ce_install prune-nightlies` culls old dated nightly tarballs from S3, keeping the newest few builds of each family. Which families may be culled comes from the YAML (`type: nightly` installables), not from a name pattern; families nothing claims are reported and never deleted. Dry run unless `--delete` is passed. It runs daily from `crontab.admin`. See `docs/nightly_pruning.md`.

## Library Configuration

Library YAML settings, build types, library types (`cshared`, `shared`, `static`, `headeronly`), `package_install` behavior, and per-language configuration are documented in `docs/library_configuration.md`.

## Library Build Status Management

The `ce_install build-status` command group manages build failure records on the Conan proxy server. Failed builds are tracked so they are not re-attempted; these commands allow clearing that status.

- **`ce_install build-status list-failed`** - List failed builds (requires at least one of `--library` or `--compiler-version`; optional `--version` to filter by library version)
- **`ce_install build-status clear-for-library LIBRARY [--version VERSION]`** - Clear failures for a library
- **`ce_install build-status clear-for-compiler COMPILER_VERSION`** - Clear failures for a compiler (e.g. `g141`, `clang1400`)

See the Build Failure Tracking section in `docs/library_configuration.md` for details.

## Terraform Integration

- Infrastructure defined in `terraform/` directory
- CloudFront distributions, ALBs, ASGs, etc. are managed via Terraform
- When adding AWS resources that need IDs (like CloudFront distributions), consider:
  1. Getting IDs from Terraform outputs
  2. Hardcoding in configuration with clear documentation
  3. Dynamic lookup via AWS APIs
