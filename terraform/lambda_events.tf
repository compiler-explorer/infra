/*
    Lambda's events-onconnect, events-ondisconnect, events-sendmessage
 */


/* main role */

data "aws_iam_policy_document" "aws_lambda_events_trust_policy" {
  statement {
    actions = ["sts:AssumeRole"]
    effect  = "Allow"
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "iam_for_lambda_events" {
  name               = "iam_for_lambda_events"
  assume_role_policy = data.aws_iam_policy_document.aws_lambda_events_trust_policy.json
}

data "aws_iam_policy_document" "aws_lambda_events_connections" {
  statement {
    sid       = "ManageConnections"
    resources = ["arn:aws:execute-api:*:*:*"]
    actions = [
      "execute-api:ManageConnections"
    ]
  }
}

resource "aws_iam_policy" "aws_lambda_events_connections" {
  name        = "aws_lambda_events_connections"
  description = "Allow ManageConnections"
  policy      = data.aws_iam_policy_document.aws_lambda_events_connections.json
}

/* logging policy */

data "aws_iam_policy_document" "aws_lambda_events_logging" {
  statement {
    sid       = "AllowLogging"
    resources = ["arn:aws:logs:*:*:*"]
    actions = [
      "logs:CreateLogGroup",
      "logs:CreateLogStream",
      "logs:PutLogEvents"
    ]
  }
}

resource "aws_iam_policy" "lambda_events_logging" {
  name        = "aws_lambda_events_logging"
  description = "Allow logging"
  policy      = data.aws_iam_policy_document.aws_lambda_events_logging.json
}

/* read from dynamodb policy */

data "aws_iam_policy_document" "aws_dynamodb_events" {
  statement {
    sid = "Allow"
    resources = [
      aws_dynamodb_table.events-connections.arn,
      "${aws_dynamodb_table.events-connections.arn}/index/*"
    ]
    actions = ["dynamodb:*"]
  }
}

resource "aws_iam_policy" "events_rw" {
  name        = "aws_events_rw"
  description = "Allow reading/writing to events-connections table"
  policy      = data.aws_iam_policy_document.aws_dynamodb_events.json
}

/* role attachments */

resource "aws_iam_role_policy_attachment" "terraform_lambda_events_policy" {
  role       = aws_iam_role.iam_for_lambda_events.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy_attachment" "lambda_events_logs" {
  role       = aws_iam_role.iam_for_lambda_events.name
  policy_arn = aws_iam_policy.lambda_events_logging.arn
}

resource "aws_iam_role_policy_attachment" "events_rw_att" {
  role       = aws_iam_role.iam_for_lambda_events.name
  policy_arn = aws_iam_policy.events_rw.arn
}

resource "aws_iam_role_policy_attachment" "aws_lambda_events_connections" {
  role       = aws_iam_role.iam_for_lambda_events.name
  policy_arn = aws_iam_policy.aws_lambda_events_connections.arn
}

/* lambda's */

resource "aws_lambda_function" "events_onconnect" {
  description       = "Lambda to events websocket connect"
  s3_bucket         = data.aws_s3_object.events_lambda_zip.bucket
  s3_key            = data.aws_s3_object.events_lambda_zip.key
  s3_object_version = data.aws_s3_object.events_lambda_zip.version_id
  source_code_hash  = chomp(data.aws_s3_object.events_lambda_zip_sha.body)
  function_name     = "events-onconnect"
  role              = aws_iam_role.iam_for_lambda_events.arn
  handler           = "events-onconnect.handler"

  runtime       = "nodejs26.x"
  architectures = ["arm64"]

  publish = true # Required for provisioned concurrency

  depends_on = [aws_cloudwatch_log_group.events_onconnect]
}

resource "aws_lambda_function" "events_ondisconnect" {
  description       = "Lambda to events websocket disconnect"
  s3_bucket         = data.aws_s3_object.events_lambda_zip.bucket
  s3_key            = data.aws_s3_object.events_lambda_zip.key
  s3_object_version = data.aws_s3_object.events_lambda_zip.version_id
  source_code_hash  = chomp(data.aws_s3_object.events_lambda_zip_sha.body)
  function_name     = "events-ondisconnect"
  role              = aws_iam_role.iam_for_lambda_events.arn
  handler           = "events-ondisconnect.handler"

  runtime       = "nodejs26.x"
  architectures = ["arm64"]

  publish = true # Required for provisioned concurrency

  depends_on = [aws_cloudwatch_log_group.events_ondisconnect]
}

resource "aws_lambda_function" "events_sendmessage" {
  description       = "Lambda to events websocket sendmessage"
  s3_bucket         = data.aws_s3_object.events_lambda_zip.bucket
  s3_key            = data.aws_s3_object.events_lambda_zip.key
  s3_object_version = data.aws_s3_object.events_lambda_zip.version_id
  source_code_hash  = chomp(data.aws_s3_object.events_lambda_zip_sha.body)
  function_name     = "events-sendmessage"
  role              = aws_iam_role.iam_for_lambda_events.arn
  handler           = "events-sendmessage.handler"
  memory_size       = 512 # Increased for better CPU and reduced GC pressure
  timeout           = 30  # Explicit timeout for API Gateway Management API calls

  runtime       = "nodejs26.x"
  architectures = ["arm64"]

  publish = true # Required for provisioned concurrency

  depends_on = [aws_cloudwatch_log_group.events_sendmessage]
}

resource "aws_cloudwatch_log_group" "events_onconnect" {
  name              = "/aws/lambda/events-onconnect"
  retention_in_days = 1 # Minimum retention for high-volume production logging
}

resource "aws_cloudwatch_log_group" "events_ondisconnect" {
  name              = "/aws/lambda/events-ondisconnect"
  retention_in_days = 1 # Minimum retention for high-volume production logging
}

resource "aws_cloudwatch_log_group" "events_sendmessage" {
  name              = "/aws/lambda/events-sendmessage"
  retention_in_days = 1 # Minimum retention for high-volume production logging
}

## S3 things for the code

data "aws_s3_object" "events_lambda_zip" {
  # Lambda zip is uploaded and rebuild by the Makefile: make upload-queue-lambda
  bucket = aws_s3_bucket.compiler-explorer.bucket
  key    = "lambdas/events-lambda-package.zip"
}

data "aws_s3_object" "events_lambda_zip_sha" {
  # Lambda zip's SHA256 is uploaded and rebuild by the Makefile: make upload-queue-lambda
  bucket = aws_s3_bucket.compiler-explorer.bucket
  key    = "lambdas/events-lambda-package.zip.sha256"
}

## API

resource "aws_lambda_permission" "events_onconnect" {
  statement_id  = "AllowExecutionFromAPIGateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.events_onconnect.arn
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.events_api.execution_arn}/*/*"
}

resource "aws_lambda_permission" "events_ondisconnect" {
  statement_id  = "AllowExecutionFromAPIGateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.events_ondisconnect.arn
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.events_api.execution_arn}/*/*"
}

resource "aws_lambda_permission" "events_sendmessage" {
  statement_id  = "AllowExecutionFromAPIGateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.events_sendmessage.arn
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.events_api.execution_arn}/*/*"
}

# API Gateway invokes each lambda through its "live" alias, which follows the latest
# published version. Provisioned concurrency is attached to the alias, so it only keeps
# environments warm if invocations go through the alias too.
resource "aws_lambda_alias" "events_sendmessage_live" {
  name             = "live"
  function_name    = aws_lambda_function.events_sendmessage.function_name
  function_version = aws_lambda_function.events_sendmessage.version
}

resource "aws_lambda_permission" "events_sendmessage_live" {
  statement_id  = "AllowExecutionFromAPIGateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.events_sendmessage.function_name
  qualifier     = aws_lambda_alias.events_sendmessage_live.name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.events_api.execution_arn}/*/*"
}

resource "aws_lambda_provisioned_concurrency_config" "events_sendmessage" {
  function_name                     = aws_lambda_function.events_sendmessage.function_name
  provisioned_concurrent_executions = 5 # Increased for higher concurrent result processing
  qualifier                         = aws_lambda_alias.events_sendmessage_live.name
}

resource "aws_lambda_alias" "events_onconnect_live" {
  name             = "live"
  function_name    = aws_lambda_function.events_onconnect.function_name
  function_version = aws_lambda_function.events_onconnect.version
}

resource "aws_lambda_permission" "events_onconnect_live" {
  statement_id  = "AllowExecutionFromAPIGateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.events_onconnect.function_name
  qualifier     = aws_lambda_alias.events_onconnect_live.name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.events_api.execution_arn}/*/*"
}

resource "aws_lambda_provisioned_concurrency_config" "events_onconnect" {
  function_name                     = aws_lambda_function.events_onconnect.function_name
  provisioned_concurrent_executions = 1
  qualifier                         = aws_lambda_alias.events_onconnect_live.name
}

resource "aws_lambda_alias" "events_ondisconnect_live" {
  name             = "live"
  function_name    = aws_lambda_function.events_ondisconnect.function_name
  function_version = aws_lambda_function.events_ondisconnect.version
}

resource "aws_lambda_permission" "events_ondisconnect_live" {
  statement_id  = "AllowExecutionFromAPIGateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.events_ondisconnect.function_name
  qualifier     = aws_lambda_alias.events_ondisconnect_live.name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.events_api.execution_arn}/*/*"
}

resource "aws_lambda_provisioned_concurrency_config" "events_ondisconnect" {
  function_name                     = aws_lambda_function.events_ondisconnect.function_name
  provisioned_concurrent_executions = 1
  qualifier                         = aws_lambda_alias.events_ondisconnect_live.name
}
