module "oidc_provider" {
  source = "github.com/philips-labs/terraform-aws-github-oidc//modules/provider?ref=v0.8.1"
}

module "oidc_repo_sonar_source" {
  source = "github.com/philips-labs/terraform-aws-github-oidc?ref=v0.8.1"

  openid_connect_provider_arn = module.oidc_provider.openid_connect_provider.arn
  repo                        = "SonarSource/sonar-cpp"
  role_name                   = "SonarSource"

  default_conditions = ["allow_all"]

  # Restrict to just 'master' (the SS repo uses this and the oidc provider only supports 'main')
  conditions = [{
    test     = "StringLike"
    variable = "token.actions.githubusercontent.com:sub"
    values   = ["repo:SonarSource/sonar-cpp:ref:refs/heads/master"]
  }]
}

data "aws_iam_policy_document" "s3_sonar" {
  statement {
    actions   = ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.compiler-explorer.arn}/opt-nonfree/sonar/*"]
  }
}

resource "aws_iam_role_policy" "s3_sonar" {
  name   = "s3-policy"
  role   = module.oidc_repo_sonar_source.role.name
  policy = data.aws_iam_policy_document.s3_sonar.json
}

module "oidc_repo_brontosource" {
  source = "github.com/philips-labs/terraform-aws-github-oidc?ref=v0.8.1"

  openid_connect_provider_arn = module.oidc_provider.openid_connect_provider.arn
  repo                        = "brontosource/repo"
  role_name                   = "brontosource"

  default_conditions = ["allow_all"]
}

data "aws_iam_policy_document" "s3_bronto" {
  statement {
    actions   = ["s3:PutObject", "s3:GetObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.compiler-explorer.arn}/opt-nonfree/brontosource/*"]
  }
}

resource "aws_iam_role_policy" "s3_bronto" {
  name   = "s3-policy"
  role   = module.oidc_repo_brontosource.role.name
  policy = data.aws_iam_policy_document.s3_bronto.json
}

# Not really third party but
module "oidc_repo_explain" {
  source = "github.com/philips-labs/terraform-aws-github-oidc?ref=v0.8.1"

  openid_connect_provider_arn = module.oidc_provider.openid_connect_provider.arn
  repo                        = "compiler-explorer/explain"
  role_name                   = "explain-ci"

  default_conditions = ["allow_main"]
}

data "aws_iam_policy_document" "ce_explain" {
  # ECR public
  statement {
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    actions = [
      "ecr:BatchGetImage",
      "ecr:BatchCheckLayerAvailability",
      "ecr:CompleteLayerUpload",
      "ecr:GetDownloadUrlForLayer",
      "ecr:InitiateLayerUpload",
      "ecr:PutImage",
    "ecr:UploadLayerPart"]
    resources = [aws_ecr_repository.explain.arn]
  }
}

resource "aws_iam_role_policy" "ce_explain" {
  name   = "ce-explain-policy"
  role   = module.oidc_repo_explain.role.name
  policy = data.aws_iam_policy_document.ce_explain.json
}

# compiler-explorer's post_deploy_check runs `ce builds check_hashes` on a GitHub-hosted runner. It gets this
# short-lived, read-only role rather than the long-lived `github` user keys, as it runs infra main and unpinned
# Python dependencies. Any branch push in the repo deploys, so any branch may assume it; pull requests may not.
module "oidc_repo_ce_post_deploy_check" {
  source = "github.com/philips-labs/terraform-aws-github-oidc?ref=v0.8.1"

  openid_connect_provider_arn = module.oidc_provider.openid_connect_provider.arn
  repo                        = "compiler-explorer/compiler-explorer"
  role_name                   = "ce-post-deploy-check"

  default_conditions = ["deny_pull_request"]
  conditions = [{
    test     = "StringLike"
    variable = "token.actions.githubusercontent.com:sub"
    values   = ["repo:compiler-explorer/compiler-explorer:ref:refs/heads/*"]
  }]
}

data "aws_iam_policy_document" "ce_post_deploy_check" {
  statement {
    sid       = "ListReleases"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.compiler-explorer.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["dist/*"]
    }
  }
  statement {
    sid       = "ReadReleases"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.compiler-explorer.arn}/dist/*"]
  }
  # Without ListBucket, HeadObject on a missing key returns 403 rather than 404, and check_hashes only treats 404
  # as "not uploaded yet", so every newly named static file would fail the check.
  statement {
    sid       = "ReadCdn"
    actions   = ["s3:ListBucket", "s3:GetObject"]
    resources = [aws_s3_bucket.ce-cdn-net.arn, "${aws_s3_bucket.ce-cdn-net.arn}/*"]
  }
}

resource "aws_iam_role_policy" "ce_post_deploy_check" {
  name   = "s3-read"
  role   = module.oidc_repo_ce_post_deploy_check.role.name
  policy = data.aws_iam_policy_document.ce_post_deploy_check.json
}
