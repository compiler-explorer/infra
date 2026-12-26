# `ce terraform plan` and `ce terraform apply`: this root, run on a throwaway machine. See README.md.

# Each has a project and a role of its own. A plan runs what's on main before anyone has seen it, so it can only read.
# An apply has full access, so it only runs the commit in the plan's id, which a person has approved.
locals {
  ce_terraform = {
    plan  = "ce-terraform-plan"
    apply = "ce-terraform"
  }
  ce_terraform_install = [
    "curl -fsSLo /tmp/terraform.zip https://releases.hashicorp.com/terraform/1.11.4/terraform_1.11.4_linux_amd64.zip",
    "echo '1ce994251c00281d6845f0f268637ba50c0005657eb3cf096b92f753b42ef4dc  /tmp/terraform.zip' | sha256sum --check --quiet",
    "unzip -qo /tmp/terraform.zip terraform -d /usr/local/bin",
    "curl -fsSLo /tmp/uv.tar.gz https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-unknown-linux-gnu.tar.gz",
    "echo '5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9  /tmp/uv.tar.gz' | sha256sum --check --quiet",
    "tar xf /tmp/uv.tar.gz -C /usr/local/bin --strip-components=1",
    # Cloned here, not by CodeBuild, so that whoever starts a build can't choose another version of the code.
    "git clone --quiet --single-branch --branch main https://github.com/compiler-explorer/infra.git /tmp/infra",
  ]
  ce_terraform_build = {
    plan = []
    apply = [
      # Doesn't show the value: a build can be started with a secret's value here.
      "[[ \"$PLAN_ID\" =~ ^[0-9]{10}-[0-9a-f]{40}$ ]] || { printf '%s\\n' \"That isn't a plan id\" '[end of ce-terraform output]'; false; }",
      "git -C /tmp/infra checkout --quiet --detach \"$${PLAN_ID#*-}\"",
    ]
  }
}

resource "aws_iam_role" "ce_terraform" {
  for_each    = local.ce_terraform
  name        = each.value
  description = "Used by the ${each.value} CodeBuild project to ${each.key} this Terraform root"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "codebuild.amazonaws.com" }
      Condition = { StringEquals = {
        "aws:SourceArn" = "arn:aws:codebuild:us-east-1:${data.aws_caller_identity.current.account_id}:project/${each.value}"
      } }
    }]
  })
}

moved {
  from = aws_iam_role.ce_terraform
  to   = aws_iam_role.ce_terraform["apply"]
}

resource "aws_iam_role_policy_attachment" "ce_terraform" {
  for_each = {
    plan  = "arn:aws:iam::aws:policy/ReadOnlyAccess"
    apply = "arn:aws:iam::aws:policy/AdministratorAccess"
  }
  role       = aws_iam_role.ce_terraform[each.key].name
  policy_arn = each.value
}

moved {
  from = aws_iam_role_policy_attachment.ce_terraform
  to   = aws_iam_role_policy_attachment.ce_terraform["apply"]
}

resource "aws_iam_role_policy" "ce_terraform_plan" {
  name = "plan"
  role = aws_iam_role.ce_terraform["plan"].name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "Log"
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.ce_terraform.arn}:*"
      },
      {
        Sid    = "SavePlansAndLambdaPackages"
        Effect = "Allow"
        Action = "s3:PutObject"
        Resource = [
          "${aws_s3_bucket.ce_terraform_plans.arn}/*",
          "${aws_s3_bucket.compiler-explorer.arn}/lambdas/*",
        ]
      },
      {
        Sid      = "LockState"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:DeleteObject"]
        Resource = "${aws_s3_bucket.compiler-explorer.arn}/terraform/terraform.tfstate.tflock"
      },
      {
        Sid      = "MissingFromReadOnlyAccess"
        Effect   = "Allow"
        Action   = "glue:GetPartitionIndexes"
        Resource = "*"
      },
      {
        Sid      = "NoStateOfOtherRoots"
        Effect   = "Deny"
        Action   = "s3:GetObject*"
        Resource = [for root in ["ce-*", "grafana*"] : "${aws_s3_bucket.compiler-explorer.arn}/terraform/${root}"]
      },
      {
        Sid    = "OnlyParametersThisRootUses"
        Effect = "Deny"
        Action = "ssm:GetParameter*"
        NotResource = [
          data.aws_ssm_parameter.anthropic_api_key.arn,
          data.aws_ssm_parameter.discord_webhook_url.arn,
          data.aws_ssm_parameter.github_bot_discord_webhook_url.arn,
          data.aws_ssm_parameter.github_bot_relay_secret.arn,
          "arn:aws:ssm:us-east-1:${data.aws_caller_identity.current.account_id}:parameter/compiler-explorer/*/active-*",
        ]
      },
    ]
  })
}

resource "aws_cloudwatch_log_group" "ce_terraform" {
  name              = "/ce/terraform"
  retention_in_days = 365
}

resource "aws_codebuild_project" "ce_terraform" {
  for_each               = local.ce_terraform
  name                   = each.value
  description            = "Runs ${each.key} for infra's main Terraform root"
  service_role           = aws_iam_role.ce_terraform[each.key].arn
  build_timeout          = 120
  concurrent_build_limit = 1

  artifacts {
    type = "NO_ARTIFACTS"
  }

  environment {
    type         = "LINUX_CONTAINER"
    compute_type = "BUILD_GENERAL1_SMALL"
    image        = "aws/codebuild/standard:7.0"

    environment_variable {
      name  = "PLANS_BUCKET"
      value = aws_s3_bucket.ce_terraform_plans.bucket
    }
  }

  source {
    type = "NO_SOURCE"
    buildspec = yamlencode({
      version = "0.2"
      env     = { shell = "bash" }
      phases = {
        install = { commands = local.ce_terraform_install }
        build   = { commands = concat(local.ce_terraform_build[each.key], ["/tmp/infra/terraform/codebuild.sh"]) }
      }
    })
  }

  logs_config {
    cloudwatch_logs {
      group_name = aws_cloudwatch_log_group.ce_terraform.name
    }
  }
}

moved {
  from = aws_codebuild_project.ce_terraform
  to   = aws_codebuild_project.ce_terraform["apply"]
}

# The text of each plan, which an apply compares with its own. Only the builds and administrators signed in through SSO may
# read them or change anything here. That includes the bucket itself: whoever could delete it could make another without
# this policy.
resource "aws_s3_bucket" "ce_terraform_plans" {
  bucket = "ce-terraform-plans"
}

resource "aws_s3_bucket_lifecycle_configuration" "ce_terraform_plans" {
  bucket = aws_s3_bucket.ce_terraform_plans.id
  rule {
    id     = "expire"
    status = "Enabled"
    filter {}
    expiration {
      days = 1
    }
  }
}

locals {
  not_ce_terraform_or_admin = { ArnNotLike = { "aws:PrincipalArn" = [
    aws_iam_role.ce_terraform["plan"].arn,
    aws_iam_role.ce_terraform["apply"].arn,
    "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/aws-reserved/sso.amazonaws.com/*AWSReservedSSO_AdministratorAccess_*",
  ] } }
}

resource "aws_s3_bucket_policy" "ce_terraform_plans" {
  bucket = aws_s3_bucket.ce_terraform_plans.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect    = "Deny"
        Principal = "*"
        NotAction = ["s3:Get*", "s3:List*"]
        Resource  = [aws_s3_bucket.ce_terraform_plans.arn, "${aws_s3_bucket.ce_terraform_plans.arn}/*"]
        Condition = local.not_ce_terraform_or_admin
      },
      {
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:GetObject*"
        Resource  = "${aws_s3_bucket.ce_terraform_plans.arn}/*"
        Condition = local.not_ce_terraform_or_admin
      },
    ]
  })
}

# The admin node may start the builds, but not change what they do: any setting overridden for one build would run as
# one of the roles above. The only thing it may pass is which plan to apply, and an apply must have one.
locals {
  no_codebuild_overrides = { for key in [
    "artifacts", "autoRetryLimit", "cache", "encryptionKey", "logsConfig", "secondaryArtifacts", "secondarySources",
    "serviceRole", "source", "source.auth.type", "source.buildspec", "source.location",
    "environment.certificate", "environment.computeType", "environment.fleet.fleetArn", "environment.image",
    "environment.imagePullCredentialsType", "environment.privilegedMode", "environment.registryCredential",
    "environment.type",
  ] : "codebuild:${key}" => "true" }
}

resource "aws_iam_role_policy" "admin_node_ce_terraform" {
  name = "ce-terraform"
  role = aws_iam_role.CompilerExplorerAdminNode.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "codebuild:StartBuild"
        Resource = aws_codebuild_project.ce_terraform["plan"].arn
        Condition = {
          Null = merge(local.no_codebuild_overrides, { "codebuild:environment.environmentVariables.name" = "true" })
        }
      },
      {
        Effect   = "Allow"
        Action   = "codebuild:StartBuild"
        Resource = aws_codebuild_project.ce_terraform["apply"].arn
        Condition = {
          "ForAllValues:StringEquals" = { "codebuild:environment.environmentVariables.name" = ["PLAN_ID"] }
          Null                        = merge(local.no_codebuild_overrides, { "codebuild:environment.environmentVariables.name" = "false" })
        }
      },
      {
        Effect   = "Allow"
        Action   = "codebuild:BatchGetBuilds"
        Resource = values(aws_codebuild_project.ce_terraform)[*].arn
      },
    ]
  })
}

# PowerUserAccess allows everything in CodeBuild, which here would be a way round its ban on changing IAM.
resource "aws_ssoadmin_permission_set_inline_policy" "poweruser_ce_terraform" {
  instance_arn       = local.sso_instance_arn
  permission_set_arn = aws_ssoadmin_permission_set.sso["poweruser"].arn
  inline_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Deny"
      NotAction = ["codebuild:BatchGet*", "codebuild:List*"]
      Resource  = values(aws_codebuild_project.ce_terraform)[*].arn
    }]
  })
}
