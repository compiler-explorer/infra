# Terraform

Two roots, each with state on S3:

* `.` -- AWS. Needs AWS credentials (`~/.aws/credentials` or SSO).
* `grafana/` -- Grafana Cloud alerting. Same AWS credentials (the Grafana
  token comes from SSM); see `docs/grafana_terraform.md`.

Some more sensitive configuration (for example the SSO users that go with `sso.tf`) is kept in
the private sister repository `compiler-explorer/ce-security`, which has its own roots and state.

In either directory:

* `terraform init` -> once, to set up (`-reconfigure` if it says the backend configuration changed)
* `terraform plan` -> previews changes
  (with read-only AWS access, add `-lock=false`; the plan can then be out of date if someone is applying)
* `terraform apply` -> applies changes

## Without your own machine

On the admin node, for the main root only:

* `ce terraform plan` -> plans what is on `main`, prints the plan and saves it
* `ce terraform apply ID` -> applies exactly that plan, within an hour. Terraform refuses it if someone has applied
  something else in the meantime

They run in CodeBuild (`codebuild.tf`, `codebuild.sh`) under a role with full access to the account. The admin node
can start the build but not change what it runs, so what's on `main` is what counts. The output is kept for a year in the log
group `/ce/terraform`. Don't stop a running apply: it leaves the state locked and the change half made.

An AI agent runs both through `ce admin run`, and each waits for approval on Discord: see `docs/admin_run.md`.

## Variables that change behaviour

* `prod_queue_scaling` (default `true`) -- scales prod's compilation fleet on SQS queue
  metrics instead of CPU. `true` gives the queue policies and no cpu-tracker; `false` gives the
  reverse, and is the revert. The commands are in `docs/ce-router-cutover-checklist.md`,
  sections H2 and I.
