# `ce terraform plan` and `ce terraform apply`: this root, run on a throwaway machine. See README.md.

resource "aws_iam_role" "ce_terraform" {
  name        = "ce-terraform"
  description = "Used by the ce-terraform CodeBuild project to apply this Terraform root"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "codebuild.amazonaws.com" }
      Condition = { StringEquals = {
        "aws:SourceArn" = "arn:aws:codebuild:us-east-1:${data.aws_caller_identity.current.account_id}:project/ce-terraform"
      } }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ce_terraform" {
  role       = aws_iam_role.ce_terraform.name
  policy_arn = "arn:aws:iam::aws:policy/AdministratorAccess"
}

resource "aws_cloudwatch_log_group" "ce_terraform" {
  name              = "/ce/terraform"
  retention_in_days = 365
}

resource "aws_codebuild_project" "ce_terraform" {
  name                   = "ce-terraform"
  description            = "Plans or applies infra's main Terraform root"
  service_role           = aws_iam_role.ce_terraform.arn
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

  # The clone is made here, not by CodeBuild, so that whoever starts a build can't choose another version of the code.
  source {
    type      = "NO_SOURCE"
    buildspec = <<-EOT
      version: 0.2
      env:
        shell: bash
      phases:
        install:
          commands:
            - curl -fsSLo /tmp/terraform.zip https://releases.hashicorp.com/terraform/1.11.4/terraform_1.11.4_linux_amd64.zip
            - echo "1ce994251c00281d6845f0f268637ba50c0005657eb3cf096b92f753b42ef4dc  /tmp/terraform.zip" | sha256sum --check --quiet
            - unzip -qo /tmp/terraform.zip terraform -d /usr/local/bin
            - curl -fsSLo /tmp/uv.tar.gz https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-unknown-linux-gnu.tar.gz
            - echo "5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9  /tmp/uv.tar.gz" | sha256sum --check --quiet
            - tar xf /tmp/uv.tar.gz -C /usr/local/bin --strip-components=1
            - git clone --quiet --branch main https://github.com/compiler-explorer/infra.git /tmp/infra
        build:
          commands:
            - /tmp/infra/terraform/codebuild.sh
    EOT
  }

  logs_config {
    cloudwatch_logs {
      group_name = aws_cloudwatch_log_group.ce_terraform.name
    }
  }
}

# Plans can contain secrets, and applying one that was tampered with would hand over the account. So only the build and
# administrators signed in through SSO may read them or change anything here. That includes the bucket itself: whoever
# could delete it could make another without this policy.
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
    aws_iam_role.ce_terraform.arn,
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

# The admin node may start the build, but not change what it does: any setting overridden for one build would run as
# the role above. The only thing it may pass is which plan to apply.
resource "aws_iam_role_policy" "admin_node_ce_terraform" {
  name = "ce-terraform"
  role = aws_iam_role.CompilerExplorerAdminNode.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "codebuild:StartBuild"
        Resource = aws_codebuild_project.ce_terraform.arn
        Condition = {
          "ForAllValues:StringEquals" = { "codebuild:environment.environmentVariables.name" = ["PLAN_ID"] }
          Null = { for key in [
            "artifacts", "autoRetryLimit", "cache", "encryptionKey", "logsConfig", "secondaryArtifacts", "secondarySources",
            "serviceRole", "source", "source.auth.type", "source.buildspec", "source.location",
            "environment.certificate", "environment.computeType", "environment.fleet.fleetArn", "environment.image",
            "environment.imagePullCredentialsType", "environment.privilegedMode", "environment.registryCredential",
            "environment.type",
          ] : "codebuild:${key}" => "true" }
        }
      },
      {
        Effect   = "Allow"
        Action   = "codebuild:BatchGetBuilds"
        Resource = aws_codebuild_project.ce_terraform.arn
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
      Resource  = aws_codebuild_project.ce_terraform.arn
    }]
  })
}
