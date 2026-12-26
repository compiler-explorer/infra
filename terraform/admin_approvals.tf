# AI agents can't run commands on the admin node. They can ask to, and a person approves each command with a button on
# Discord: see docs/admin_run.md and events-lambda/admin-approvals.js. People run theirs through Systems Manager.
#
# Two SecureStrings are set by hand, and only read when they're needed, so that they aren't in the Terraform state or
# in the Lambdas' settings, which agents can read:
#   /admin/approvals_discord_app   {"bot_token": "...", "public_key": "...", "channel_id": "..."}
#   /admin/discord_user_ids        {"mattgodbolt": "123"}, from SSO username to Discord user id
#
# An Approve counts if it comes from someone in the SSO group "admin" (sso.tf).

# Kept as a record of what was asked for and who decided.
resource "aws_dynamodb_table" "admin_approvals" {
  name         = "admin-approvals"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "id"

  attribute {
    name = "id"
    type = "S"
  }

  lifecycle {
    prevent_destroy = true
  }
}

# Only the two Lambdas can change a request, whatever else an identity's own policy allows.
resource "aws_dynamodb_resource_policy" "admin_approvals" {
  resource_arn = aws_dynamodb_table.admin_approvals.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "OnlyTheLambdasWrite"
      Effect    = "Deny"
      Principal = "*"
      Action = [
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem",
        "dynamodb:BatchWriteItem",
        "dynamodb:PartiQLInsert",
        "dynamodb:PartiQLUpdate",
        "dynamodb:PartiQLDelete",
      ]
      Resource  = aws_dynamodb_table.admin_approvals.arn
      Condition = { ArnNotEquals = { "aws:PrincipalArn" = [for role in aws_iam_role.admin_approvals : role.arn] } }
    }]
  })
}

data "aws_iam_policy_document" "admin_approvals_common" {
  statement {
    sid       = "ReadDiscordSettings"
    actions   = ["ssm:GetParameters"]
    resources = [for name in ["approvals_discord_app", "discord_user_ids"] : "arn:aws:ssm:us-east-1:${data.aws_caller_identity.current.account_id}:parameter/admin/${name}"]
  }
}

data "aws_iam_policy_document" "admin_approvals" {
  for_each                = toset(["request", "decide"])
  source_policy_documents = [data.aws_iam_policy_document.admin_approvals_common.json]

  statement {
    sid       = "Requests"
    actions   = each.key == "request" ? ["dynamodb:PutItem", "dynamodb:UpdateItem"] : ["dynamodb:GetItem", "dynamodb:Scan", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.admin_approvals.arn]
  }

  dynamic "statement" {
    for_each = each.key == "decide" ? [1] : []
    content {
      sid     = "RunOnAdminNode"
      actions = ["ssm:SendCommand"]
      resources = [
        aws_instance.AdminNode.arn,
        "arn:aws:ssm:us-east-1::document/AWS-RunShellScript",
      ]
    }
  }

  dynamic "statement" {
    for_each = each.key == "decide" ? [1] : []
    content {
      sid       = "SeeWhoIsAnAdmin"
      actions   = ["identitystore:GetUserId", "identitystore:IsMemberInGroups"]
      resources = ["*"]
    }
  }

  dynamic "statement" {
    for_each = each.key == "decide" ? [1] : []
    content {
      sid       = "SeeHowItWent"
      actions   = ["ssm:ListCommands", "ssm:GetCommandInvocation"]
      resources = ["*"]
    }
  }
}

resource "aws_iam_role" "admin_approvals" {
  for_each           = data.aws_iam_policy_document.admin_approvals
  name               = "admin-approvals-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.aws_lambda_trust_policy.json
}

resource "aws_iam_role_policy" "admin_approvals" {
  for_each = data.aws_iam_policy_document.admin_approvals
  role     = aws_iam_role.admin_approvals[each.key].id
  policy   = each.value.json
}

resource "aws_iam_role_policy_attachment" "admin_approvals_logs" {
  for_each   = aws_iam_role.admin_approvals
  role       = each.value.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_cloudwatch_log_group" "admin_approvals" {
  for_each          = aws_iam_role.admin_approvals
  name              = "/aws/lambda/admin-approvals-${each.key}"
  retention_in_days = 90
}

resource "aws_lambda_function" "admin_approvals" {
  for_each          = aws_iam_role.admin_approvals
  description       = each.key == "request" ? "Asks on Discord for approval of an AI agent's command" : "Runs an AI agent's command on the admin node once it's approved on Discord"
  s3_bucket         = data.aws_s3_object.events_lambda_zip.bucket
  s3_key            = data.aws_s3_object.events_lambda_zip.key
  s3_object_version = data.aws_s3_object.events_lambda_zip.version_id
  source_code_hash  = chomp(data.aws_s3_object.events_lambda_zip_sha.body)
  function_name     = "admin-approvals-${each.key}"
  role              = each.value.arn
  handler           = "admin-approvals.${each.key}"
  runtime           = "nodejs26.x"
  architectures     = ["arm64"]
  timeout           = 30
  # Discord wants an answer within three seconds, and more memory comes with more CPU.
  memory_size = 1024
  # One of them has a public URL: cap what a flood can bill.
  reserved_concurrent_executions = 5

  environment {
    variables = each.key == "decide" ? {
      ADMIN_NODE        = aws_instance.AdminNode.id
      ADMIN_GROUP_ID    = aws_identitystore_group.sso["admin"].group_id
      IDENTITY_STORE_ID = local.sso_identity_store_id
    } : {}
  }
  depends_on = [aws_cloudwatch_log_group.admin_approvals]
}

# Each agent may only use the alias with its own name, which is how the Lambda knows who is asking.
resource "aws_lambda_alias" "admin_approvals_agent" {
  for_each         = aws_iam_user.agent
  name             = each.value.name
  function_name    = aws_lambda_function.admin_approvals["request"].function_name
  function_version = "$LATEST"
}

resource "aws_iam_group_policy" "agents_ask_for_approval" {
  name  = "agents-ask-for-approval"
  group = aws_iam_group.agents.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid      = "AskAsThemselves"
      Effect   = "Allow"
      Action   = "lambda:InvokeFunction"
      Resource = "${aws_lambda_function.admin_approvals["request"].arn}:$${aws:username}"
    }]
  })
}

# Public by necessity, as Discord can't sign AWS requests. The Lambda checks Discord's own signature.
resource "aws_lambda_function_url" "admin_approvals" {
  function_name      = aws_lambda_function.admin_approvals["decide"].function_name
  authorization_type = "NONE"
}

resource "aws_lambda_permission" "admin_approvals_url" {
  statement_id           = "AllowPublicFunctionUrl"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.admin_approvals["decide"].function_name
  principal              = "*"
  function_url_auth_type = "NONE"
}

resource "aws_lambda_permission" "admin_approvals_invoke" {
  statement_id             = "AllowPublicInvokeViaFunctionUrl"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.admin_approvals["decide"].function_name
  principal                = "*"
  invoked_via_function_url = true
}

output "admin_approvals_url" {
  description = "Interactions endpoint URL for the Discord application"
  value       = aws_lambda_function_url.admin_approvals.function_url
}

resource "aws_cloudwatch_event_rule" "admin_approvals" {
  name        = "admin-approvals-command-ended"
  description = "The end of any Systems Manager command, so that Discord can say how an agent's went"
  event_pattern = jsonencode({
    source        = ["aws.ssm"]
    "detail-type" = ["EC2 Command Status-change Notification"]
    detail        = { status = ["Success", "Failed", "TimedOut", "Cancelled"] }
  })
}

resource "aws_cloudwatch_event_target" "admin_approvals" {
  rule = aws_cloudwatch_event_rule.admin_approvals.name
  arn  = aws_lambda_function.admin_approvals["decide"].arn
}

resource "aws_lambda_permission" "admin_approvals_events" {
  statement_id  = "AllowEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.admin_approvals["decide"].function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.admin_approvals.arn
}

resource "aws_cloudwatch_event_rule" "admin_approvals_expire" {
  name                = "admin-approvals-expire"
  description         = "Takes the buttons off agents' requests that nobody approved in time"
  schedule_expression = "rate(5 minutes)"
}

resource "aws_cloudwatch_event_target" "admin_approvals_expire" {
  rule = aws_cloudwatch_event_rule.admin_approvals_expire.name
  arn  = aws_lambda_function.admin_approvals["decide"].arn
}

resource "aws_lambda_permission" "admin_approvals_expire" {
  statement_id  = "AllowExpirySchedule"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.admin_approvals["decide"].function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.admin_approvals_expire.arn
}
