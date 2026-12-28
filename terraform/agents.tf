# AWS accounts for people's AI agents: one IAM user per person, named after them, so that AWS itself says whose agent
# did something. To add one, add its owner's AWS user name here and make it an access key by hand.
#
# The "-agent" suffix matters: `ce admin run` and the alerts in ce-security tell agents by it.
#
# An agent's own permissions are read-only. It can ask for a command on the admin node, which a person has to approve
# (admin_approvals.tf), and run commands on the profile test instance (profile-test.tf).
locals {
  agent_owners = toset(["mattgodbolt"])
}

resource "aws_iam_user" "agent" {
  for_each = local.agent_owners
  name     = "${each.key}-agent"
  tags = {
    Description = "The AI agent of ${each.key}"
  }
  lifecycle {
    # Its access key isn't in Terraform, and would be lost.
    prevent_destroy = true
  }
}

# This was a user called "molty". Renaming a user keeps its access keys.
moved {
  from = aws_iam_user.molty
  to   = aws_iam_user.agent["mattgodbolt"]
}

resource "aws_iam_group" "agents" {
  name = "agents"
}

resource "aws_iam_user_group_membership" "agent" {
  for_each = local.agent_owners
  user     = aws_iam_user.agent[each.key].name
  groups   = [aws_iam_group.agents.name]
  # So that an agent is never without the ban on reading secrets.
  depends_on = [aws_iam_group_policy.agents_readonly_extras]
}

resource "aws_iam_group_policy_attachment" "agents_readonly" {
  for_each = toset([
    "arn:aws:iam::aws:policy/AWSBillingReadOnlyAccess",
    "arn:aws:iam::aws:policy/ReadOnlyAccess",
  ])
  group      = aws_iam_group.agents.name
  policy_arn = each.value
}

resource "aws_iam_group_policy" "agents_readonly_extras" {
  name  = "agents-readonly-extras"
  group = aws_iam_group.agents.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "NoSecrets"
        Effect   = "Deny"
        Action   = ["ssm:GetParameter*", "secretsmanager:GetSecretValue"]
        Resource = "*"
      },
      {
        # The state of every Terraform root, old versions included. `ce terraform` runs as another role.
        Sid      = "NoTerraformState"
        Effect   = "Deny"
        Action   = "s3:GetObject*"
        Resource = "arn:aws:s3:::compiler-explorer/terraform/*"
      },
      {
        # All of these return functions' settings.
        Sid    = "NoLambdaEnvironments"
        Effect = "Deny"
        Action = [
          "lambda:GetFunction",
          "lambda:GetFunctionConfiguration",
          "lambda:ListFunctions",
          "lambda:ListVersionsByFunction",
        ]
        Resource = "*"
      },
      {
        Sid    = "AthenaQueries"
        Effect = "Allow"
        Action = [
          "athena:StartQueryExecution",
          "athena:StopQueryExecution",
          "athena:GetQueryExecution",
          "athena:GetQueryResults",
        ]
        Resource = aws_athena_workgroup.agents.arn
      },
      {
        Sid      = "AthenaResultsOutput"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:AbortMultipartUpload"]
        Resource = "${aws_s3_bucket.compiler-explorer-logs.arn}/athena-results/molty/*"
      },
    ]
  })
}
