# Grafana Cloud configuration in Terraform

`terraform/grafana/` manages part of our Grafana Cloud stack
(`https://ce.grafana.net`): the alert rules we rely on, and over time the
contact points and key dashboards. Terraform only touches resources declared
there; ad-hoc dashboards and experiments made in the UI are invisible to it.

Managed today: folder **CE Alerts** and its rule groups -- Instance Restarts
(app restarted in place, infra#2313), Host Disk (root and conan-server disks
low, infra#2310), Staging Instances (staging left running). Every hand-made
alert has been adopted or replaced; the remaining rules in the stack
(`integrations-linux-node`, and the ones the synthetic monitoring plugin
generates) are vendor/plugin-owned -- leave them alone. The synthetic monitoring checks and their alerts (godbolt.org, its
compiler list API and the public conan pages) are managed in `synthetics.tf`. Contact point **Discord Alerts** is managed here too (provisioned, so read-only in the UI); its
webhook comes from SSM `/admin/discord_webhook_url`, shared with the AWS root's
`cloudwatch_to_discord` Lambda so CloudWatch and Grafana alerts reach the same
channel. Change the channel by updating that parameter and applying both roots.
Dashboard **Queue Scaling** (`dashboards.tf`, uid `ce-queue-scaling`) graphs the
arrival rate per healthy instance for prod and beta. For beta that is the metric its
arrival-rate policies track (it also has queue-depth policies), so keep its target in step with
their `target_value` in `../beta-blue-green.tf`.
Prod scales on queue depth and slot utilisation instead (`../prod-blue-green.tf`), so the
target drawn for prod no longer matches a policy.
Dashboard **Queue Latencies** (uid `8QNHEclVk`, `dashboards/queue-latencies.json`) shows
queue-wait heatmaps from Prometheus plus a CloudWatch row with per-queue SQS depth and
oldest-message age for prod. Edit the JSON, not the UI.
Dashboard **Compiler Explorer Public Dashboard** (uid `sf2UXlzVk`) and its public
share are managed here too (`dashboards.tf`). The share's access token
is the one `stats.compiler-explorer.com` redirects to (`../alb.tf`), so don't
regenerate it in the UI. A UI edit is overwritten on the next apply.

Provisioned rules are read-only in the UI (the "Provisioned" badge); use
silences during incidents. To experiment, build a rule in another folder,
then port it to HCL -- `GET /api/v1/provisioning/alert-rules/export?format=hcl`
gives a starting point.

## Running

A normal Terraform root with its own state
(`s3://compiler-explorer/terraform/grafana.tfstate`). `terraform init/plan/apply`
in `terraform/grafana`, or `make grafana-init/-plan/-apply`. The AWS root is
separate and never needs Grafana credentials.

## Credentials

The provider reads a token for the `terraform-infra` service account (basic
role Editor) from SSM `/admin/grafanaTerraformToken`, so anyone with AWS
credentials can plan and apply. The token lands in the grafana state file,
same exposure as other secrets in the AWS state. Rotate by creating
a new service-account token and `aws ssm put-parameter --overwrite`.

Synthetic monitoring uses a separate access token, read from SSM
`/admin/grafanaSyntheticsToken`. Create one in Grafana under Testing & synthetics,
Synthetics, Config, Access tokens.

Folders with restricted permissions are invisible to the service account;
rules in them cannot be listed, adopted or deleted with this token.

## Adopting existing objects

Add an `import {}` block plus the matching resource in one PR; delete the
block once applied. (The legacy `terraform import` command does not work here
because the provider config depends on a data source.) Import ids:

- `grafana_folder`: folder uid (from the `/dashboards/f/<uid>/` URL)
- `grafana_rule_group`: `"<folder uid>:<group name>"`; keep existing rule uids
  for in-place updates
- `grafana_apps_notifications_receiver_v1beta1` (a contact point): its uid, which is `metadata.name` in
  `GET /apis/notifications.alerting.grafana.app/v1beta1/namespaces/stacks-145730/receivers`. Copy the uid of
  each integration from there too. The API never returns secure fields such as webhook URLs, so
  supply the real value (via `data "aws_ssm_parameter"`); it then sits in state
- `grafana_synthetic_monitoring_check` and `grafana_synthetic_monitoring_check_alerts`:
  the check's numeric id
- `grafana_dashboard`: dashboard uid; keep JSON in a file via `config_json`

The notification policy tree is managed in `main.tf` as a whole (`grafana_notification_policy` is a singleton); rules still use
`notification_settings` to name a contact point directly. Deliberately not managed: the node-side agent config (`grafana/agent.yaml`, baked into images).

## Adding a rule

Copy an existing `rule {}`: instant Prometheus query `A` on
`grafanacloud-prom`, threshold expression `B`, `condition = "B"`,
`notification_settings` naming the contact point, and a stable `uid`. If a
perpetual `model` diff appears after apply, paste the normalised `model` from
the export endpoint above.
