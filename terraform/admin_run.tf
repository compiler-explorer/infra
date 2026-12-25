# `ce admin run`: commands sent to the admin node through Systems Manager. See docs/admin_run.md.

resource "aws_cloudwatch_log_group" "admin_run" {
  name              = "/ce/admin-run"
  retention_in_days = 365
}
