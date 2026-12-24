# `ce admin run`: commands sent to the admin node through Systems Manager. See docs/admin_run.md.

resource "aws_cloudwatch_log_group" "admin_run" {
  name              = "/ce/admin-run"
  retention_in_days = 365
}

# Following a command and reading its log are covered by ReadOnlyAccess, and cancelling one by agents_profile_test.
resource "aws_iam_group_policy" "agents_admin_run" {
  name  = "agents-admin-run"
  group = aws_iam_group.agents.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "RunShellOnAdminNode"
        Effect = "Allow"
        Action = "ssm:SendCommand"
        Resource = [
          aws_instance.AdminNode.arn,
          "arn:aws:ssm:us-east-1::document/AWS-RunShellScript",
        ]
      },
    ]
  })
}
