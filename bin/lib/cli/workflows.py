from __future__ import annotations

import json
import subprocess
import sys
import time

import click

from lib.cli import cli
from lib.env import Config
from lib.github_app import dispatch_workflow, get_github_app_token
from lib.nightly_builds import plan_nightly_builds


@cli.group()
def workflows():
    """Manage GitHub workflows."""


@workflows.command("run")
@click.argument("repo")
@click.argument("workflow")
@click.option("--field", "-f", multiple=True, help="Field to pass to workflow (format: name=value)")
@click.option("--dry-run", is_flag=True, help="Print the command without executing")
@click.option("--wait", is_flag=True, help="Wait for workflow to complete")
@click.pass_obj
def run_generic(cfg: Config, repo: str, workflow: str, field: tuple, dry_run: bool, wait: bool):
    """Trigger any workflow in any Compiler Explorer repository.

    REPO: Repository name (e.g., 'compiler-explorer' or 'infra')
    WORKFLOW: Workflow file name (e.g., 'deploy-win.yml')

    Example:
        ce workflows run compiler-explorer deploy-win.yml -f buildnumber=gh-12345 -f branch=main
    """
    _trigger_workflow(repo, workflow, list(field), dry_run, wait, f"Triggering workflow {workflow} in {repo}")


@workflows.command("dispatch")
@click.argument("repo")
@click.argument("workflow")
def dispatch(repo: str, workflow: str):
    """Start WORKFLOW in REPO on main as the compiler-explorer-bot GitHub App.

    The admin crontab uses this to start the nightly workflows on time, as GitHub's own
    `schedule` trigger can fire many hours late (#2859). Needs no gh login, only the
    app credentials in SSM.

    Example:
        ce workflows dispatch infra install-nightly-compilers.yaml
    """
    dispatch_workflow(get_github_app_token(), repo, workflow)
    print(f"Dispatched {workflow} in {repo}")


@workflows.command("nightly-builds")
@click.option("--dry-run", is_flag=True, help="List what would be built, and why, without starting anything")
def nightly_builds(dry_run: bool):
    """Start the compiler-workflows daily builds whose sources have changed.

    The admin crontab runs this nightly. Builds whose repositories are all still at the commits
    of their last build are left out, as they would only report SKIPPED.
    """
    plans = plan_nightly_builds()
    for plan in plans:
        print(f"{'build' if plan.needed else 'skip '} {plan.build.name}: {plan.reason}")
    needed = [plan.build for plan in plans if plan.needed]
    print(f"{len(needed)} of {len(plans)} daily builds need building")
    if dry_run:
        return
    token = get_github_app_token()
    failed = []
    for build in needed:
        # A dispatched build installs itself by default; the nightly install job picks these up instead
        inputs = {"install": "false"} if build.installs else {}
        try:
            dispatch_workflow(token, "compiler-workflows", f"build-daily-{build.name}.yml", inputs=inputs)
        except RuntimeError as e:
            print(e, file=sys.stderr)
            failed.append(build.name)
    print(f"Dispatched {len(needed) - len(failed)} builds")
    if failed:
        raise click.ClickException(f"Failed to dispatch: {', '.join(failed)}")


@workflows.command("run-discovery")
@click.argument("buildnumber")
@click.option(
    "--environment",
    type=click.Choice(["staging", "beta", "prod"]),
    default="staging",
    help="Environment to run discovery for (default: staging)",
)
@click.option("--branch", default="main", help="Branch to use for discovery (default: main)")
@click.option("--skip-remote-checks", default="", help="Comma separated list of remote checks to skip")
@click.option("--dry-run", is_flag=True, help="Print the command without executing")
@click.option("--wait", is_flag=True, help="Wait for workflow to complete")
@click.pass_obj
def run_discovery(
    cfg: Config,
    buildnumber: str,
    environment: str,
    branch: str,
    skip_remote_checks: str,
    dry_run: bool,
    wait: bool,
):
    """Trigger the compiler discovery workflow.

    BUILDNUMBER: The build number for discovery (e.g., gh-12345)
    """
    fields = [f"environment={environment}", f"branch={branch}", f"buildnumber={buildnumber}"]
    if skip_remote_checks:
        fields.append(f"skip_remote_checks={skip_remote_checks}")
    _trigger_workflow(
        "infra",
        "compiler-discovery.yml",
        fields,
        dry_run,
        wait,
        f"Triggering compiler discovery for {environment} environment, branch {branch}, build {buildnumber}",
    )


@workflows.command("run-gpu-discovery")
@click.argument("buildnumber")
@click.option("--branch", default="main", help="Branch to use for discovery (default: main)")
@click.option("--dry-run", is_flag=True, help="Print the command without executing")
@click.option("--wait", is_flag=True, help="Wait for workflow to complete")
@click.pass_obj
def run_gpu_discovery(
    cfg: Config,
    buildnumber: str,
    branch: str,
    dry_run: bool,
    wait: bool,
):
    """Trigger the GPU compiler discovery workflow.

    BUILDNUMBER: The build number for discovery (e.g., gh-12345)
    """
    _trigger_workflow(
        "infra",
        "gpu-compiler-discovery.yml",
        [f"branch={branch}", f"buildnumber={buildnumber}"],
        dry_run,
        wait,
        f"Triggering GPU compiler discovery, branch {branch}, build {buildnumber}",
    )


@workflows.command("run-win-discovery")
@click.argument("buildnumber")
@click.option(
    "--environment",
    default="winstaging",
    type=click.Choice(["winstaging", "winprod"]),
    help="Environment to upload discovery for (default: winstaging)",
)
@click.option("--branch", default="main", help="Branch to use for discovery (default: main)")
@click.option("--dry-run", is_flag=True, help="Print the command without executing")
@click.option("--wait", is_flag=True, help="Wait for workflow to complete")
@click.pass_obj
def run_win_discovery(
    cfg: Config,
    buildnumber: str,
    environment: str,
    branch: str,
    dry_run: bool,
    wait: bool,
):
    """Trigger the Windows compiler discovery workflow.

    BUILDNUMBER: The build number for discovery (e.g., gh-12345)
    """
    _trigger_workflow(
        "infra",
        "win-compiler-discovery.yml",
        [f"environment={environment}", f"branch={branch}", f"buildnumber={buildnumber}"],
        dry_run,
        wait,
        f"Triggering Windows compiler discovery for {environment}, branch {branch}, build {buildnumber}",
    )


@workflows.command("deploy-win")
@click.argument("buildnumber")
@click.option("--branch", default="main", help="Branch to deploy (default: main)")
@click.option("--dry-run", is_flag=True, help="Print the command without executing")
@click.option("--wait", is_flag=True, help="Wait for workflow to complete")
@click.pass_obj
def deploy_win(cfg: Config, buildnumber: str, branch: str, dry_run: bool, wait: bool):
    """Trigger Windows deployment in the main compiler-explorer repository.

    BUILDNUMBER: The build number to deploy (e.g., gh-12345)
    """
    _trigger_workflow(
        "compiler-explorer",
        "deploy-win.yml",
        [f"buildnumber={buildnumber}", f"branch={branch}"],
        dry_run,
        wait,
        f"Triggering Windows deployment for build {buildnumber}, branch {branch}",
    )


@workflows.command("run-adhoc")
@click.option("--command", default='echo "Hello from $HOSTNAME"', help="Command to run")
@click.option("--interactive", is_flag=True, help="Start interactive debugging session")
@click.option("--timeout-minutes", default=30, help="Timeout for interactive session in minutes (default: 30)")
@click.option("--dry-run", is_flag=True, help="Print the command without executing")
@click.option("--wait", is_flag=True, help="Wait for workflow to complete")
@click.pass_obj
def run_adhoc(
    cfg: Config,
    command: str,
    interactive: bool,
    timeout_minutes: int,
    dry_run: bool,
    wait: bool,
):
    """Trigger ad-hoc command on self-hosted linux-x64 runner.

    Runs arbitrary commands on self-hosted GitHub runners for debugging or testing.
    Use --interactive to get SSH access to the runner via upterm.

    Examples:
        ce workflows run-adhoc --command "ls -la /opt"
        ce workflows run-adhoc --command "uname -a"
        ce workflows run-adhoc --interactive --timeout-minutes 60
    """
    if interactive:
        announcement = "\n".join([
            f"WARNING: Starting EXPENSIVE interactive session on linux-x64 (timeout: {timeout_minutes} minutes)",
            "   This will consume runner resources until manually cancelled!",
            "   SSH connection details will appear in the workflow logs.",
            "   Only workflow trigger user can access the session.",
            "",
            "   TO STOP THE SESSION:",
            "     1. Type 'exit' in SSH session (workflow continues running)",
            "     2. Cancel the GitHub workflow (recommended - stops immediately)",
            "     Don't wait for timeout",
            "",
            "   See docs/adhoc_runner_commands.md for detailed instructions",
        ])
    else:
        announcement = f"Running command on linux-x64: {command}"
    _trigger_workflow(
        "infra",
        "adhoc-command.yml",
        [
            f"command={command}",
            f"interactive={'true' if interactive else 'false'}",
            f"timeout_minutes={timeout_minutes}",
        ],
        dry_run,
        wait,
        announcement,
    )


@workflows.command("status")
@click.option(
    "--repo",
    help="Repository to check (default: show infra and compiler-explorer)",
)
@click.option("--limit", "-l", default=10, help="Maximum number of runs to show (default: 10)")
@click.option("--workflow", "-w", help="Filter by workflow name (e.g., 'compiler-discovery.yml')")
@click.option("--status", "-s", help="Filter by status (e.g., 'in_progress', 'completed')")
@click.option("--branch", "-b", help="Filter by branch")
@click.pass_obj
def status(cfg: Config, repo: str, limit: int, workflow: str, status: str, branch: str):
    """Show recent workflow run status.

    Shows recent workflow runs from repositories with their current status.
    By default shows both infra and compiler-explorer repositories.
    """
    # Default repositories to check if no specific repo is provided
    repos_to_check = [repo] if repo else ["infra", "compiler-explorer"]

    for i, current_repo in enumerate(repos_to_check):
        if i > 0:  # Add spacing between repositories
            print()

        cmd = ["gh", "run", "list", "-R", f"github.com/compiler-explorer/{current_repo}", "--limit", str(limit)]

        if workflow:
            cmd.extend(["--workflow", workflow])
        if status:
            cmd.extend(["--status", status])
        if branch:
            cmd.extend(["--branch", branch])

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=True)
            if result.stdout.strip():
                print(f"Recent workflow runs in {current_repo}:")
                print(result.stdout)
            else:
                print(f"No workflow runs found in {current_repo} matching the criteria")
        except subprocess.CalledProcessError as e:
            print(f"Failed to get workflow status for {current_repo}: {e.stderr}", file=sys.stderr)
            # Don't exit immediately if one repo fails, continue with others
            continue


@workflows.command("watch")
@click.argument("run_id")
@click.option(
    "--repo",
    default="infra",
    help="Repository containing the run (default: infra)",
)
@click.option("--job", help="View specific job within the run")
@click.option("--web", is_flag=True, help="Open run in browser")
@click.pass_obj
def watch(cfg: Config, run_id: str, repo: str, job: str, web: bool):
    """View details of a specific workflow run.

    RUN_ID: The workflow run ID to view
    """
    cmd = ["gh", "run", "view", run_id, "-R", f"github.com/compiler-explorer/{repo}"]

    if job:
        cmd.extend(["--job", job])
    if web:
        cmd.append("--web")

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        if result.stdout:
            print(result.stdout)
    except subprocess.CalledProcessError as e:
        print(f"Failed to view workflow run: {e.stderr}", file=sys.stderr)
        sys.exit(1)


@workflows.command("list")
@click.pass_obj
def list_workflows(cfg: Config):
    """List available GitHub workflows."""
    print("Workflows in compiler-explorer/infra:")
    infra_workflows = [
        ("compiler-discovery.yml", "Compiler discovery workflow"),
        ("gpu-compiler-discovery.yml", "GPU compiler discovery workflow"),
        ("win-compiler-discovery.yml", "Windows compiler discovery workflow"),
        ("win-lib-build.yaml", "Windows library build"),
        ("release.yml", "Release operations (non-prod deploy/shutdown/cleanup)"),
        ("update-compilers.yml", "Update compilers"),
        ("update-libs.yml", "Update libraries"),
    ]
    for workflow_file, description in infra_workflows:
        print(f"  {workflow_file}: {description}")

    print("\nWorkflows in compiler-explorer/compiler-explorer:")
    ce_workflows = [
        ("deploy-win.yml", "Windows deployment"),
    ]
    for workflow_file, description in ce_workflows:
        print(f"  {workflow_file}: {description}")


def _trigger_workflow(repo: str, workflow: str, fields: list[str], dry_run: bool, wait: bool, announcement: str):
    """Run `gh workflow run` with the given fields, or just print the command when dry_run is set."""
    cmd = ["gh", "workflow", "run", workflow]
    for field in fields:
        cmd.extend(["--field", field])
    cmd.extend(["-R", f"github.com/compiler-explorer/{repo}"])

    if dry_run:
        print(" ".join(cmd))
        return

    print(announcement)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        if result.stdout:
            print(result.stdout)
        print("Workflow triggered successfully")

        if wait:
            wait_for_workflow_completion(repo, workflow)
    except subprocess.CalledProcessError as e:
        print(f"Failed to trigger workflow: {e.stderr}", file=sys.stderr)
        sys.exit(1)


def wait_for_workflow_completion(repo: str, workflow: str):
    """Wait for the most recent workflow run to complete."""
    print(f"\nWaiting for {workflow} in {repo} to complete...")

    # First, get the most recent run ID for this workflow
    cmd = [
        "gh",
        "run",
        "list",
        "-R",
        f"github.com/compiler-explorer/{repo}",
        "--workflow",
        workflow,
        "--limit",
        "1",
        "--json",
        "databaseId,status",
    ]

    # Give the workflow a moment to start
    time.sleep(5)

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        runs = json.loads(result.stdout)
        if not runs:
            print("No workflow run found")
            return

        run_id = runs[0]["databaseId"]
        print(f"Monitoring run {run_id}")

        # Poll the status until completion
        while True:
            cmd = [
                "gh",
                "run",
                "view",
                str(run_id),
                "-R",
                f"github.com/compiler-explorer/{repo}",
                "--json",
                "status,conclusion",
            ]

            result = subprocess.run(cmd, capture_output=True, text=True, check=True)
            run_info = json.loads(result.stdout)

            status = run_info["status"]
            conclusion = run_info.get("conclusion", "")

            if status == "completed":
                if conclusion == "success":
                    print("\nWorkflow completed successfully!")
                else:
                    print(f"\nWorkflow completed with conclusion: {conclusion}")
                    if conclusion == "failure":
                        sys.exit(1)
                break
            else:
                print(f"Status: {status}...", end="\r")
                time.sleep(10)

    except subprocess.CalledProcessError as e:
        print(f"\nFailed to monitor workflow: {e.stderr}", file=sys.stderr)
        sys.exit(1)
    except json.JSONDecodeError as e:
        print(f"\nFailed to parse workflow status: {e}", file=sys.stderr)
        sys.exit(1)
