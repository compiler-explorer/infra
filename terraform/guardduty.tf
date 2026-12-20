# GuardDuty watches CloudTrail, VPC flow logs and DNS logs in every enabled region, and
# findings of medium severity and above go to the same alerts topic as the CloudWatch alarms.
#
# Only the base detector is managed here. The paid add-ons (S3 data events, malware scanning,
# runtime monitoring and so on) are off: turning one on is a cost decision to take on its own.

locals {
  # Region => detector id, used only to bring the existing detectors into state.
  # Remove this map and the import blocks once that has been applied.
  guardduty_detectors = {
    "ap-northeast-1" = "f610de993608401eabf83856c47fc5c3"
    "ap-northeast-2" = "0fbbc4630fe449edb747773ac3dc4d13"
    "ap-northeast-3" = "f25cea4b50b6451f8530a79f10b9377f"
    "ap-south-1"     = "adfb4346ec834c078272026fb3804726"
    "ap-southeast-1" = "2110ed86d4294802a5b35d8454c5f22e"
    "ap-southeast-2" = "212f12ca165941b78f2918245d8db745"
    "ca-central-1"   = "67ae32aa92f8445aad99608cd9491031"
    "eu-central-1"   = "7529f8dd05244358abd5de05ef83e494"
    "eu-north-1"     = "4593cd6d38f847eebfe0ddadc18b0bfa"
    "eu-west-1"      = "9dfceda043144b719a9724b6881cf75b"
    "eu-west-2"      = "24b9a6e1db08450f805977557e552cdf"
    "eu-west-3"      = "9039fa38807e46468cb58ff054943e04"
    "sa-east-1"      = "b39ebe5ba0c046da86c9d02bcb0b4b9d"
    "us-east-1"      = "daac5c3e1e7544d4974cbd33cc7befda"
    "us-east-2"      = "738cacaa79594a22b4dd701e46057742"
    "us-west-1"      = "d1cb3d3913d747b2ae8b2b13c047f753"
    "us-west-2"      = "3ff9bf5338164a76978082a4df6b9609"
  }
}

import {
  for_each = local.guardduty_detectors
  to       = aws_guardduty_detector.all[each.key]
  id       = "${each.value}@${each.key}"
}

resource "aws_guardduty_detector" "all" {
  for_each                     = local.guardduty_detectors
  region                       = each.key
  enable                       = true
  finding_publishing_frequency = "FIFTEEN_MINUTES"
}

# Findings stay in the region that raised them: this rule covers us-east-1, where everything we run lives.
resource "aws_cloudwatch_event_rule" "guardduty_findings" {
  name        = "guardduty-findings-to-alerts"
  description = "GuardDuty findings of medium severity and above go to the alerts topic"
  event_pattern = jsonencode({
    source      = ["aws.guardduty"]
    detail-type = ["GuardDuty Finding"]
    detail      = { severity = [{ numeric = [">=", 4] }] }
  })
}

import {
  to = aws_cloudwatch_event_rule.guardduty_findings
  id = "guardduty-findings-to-alerts"
}

# The transformer gives the finding the shape of a CloudWatch alarm, which is what the topic's
# subscribers (the cloudwatch_to_discord lambda and the on-call integration) know how to read.
# Trigger has to be an object, as it is in a real alarm.
resource "aws_cloudwatch_event_target" "guardduty_findings" {
  rule      = aws_cloudwatch_event_rule.guardduty_findings.name
  target_id = "alerts-topic"
  arn       = data.aws_sns_topic.alert.arn
  input_transformer {
    input_paths = {
      type   = "$.detail.type"
      title  = "$.detail.title"
      sev    = "$.detail.severity"
      region = "$.region"
      desc   = "$.detail.description"
      id     = "$.detail.id"
    }
    input_template = <<-EOT
      {"Trigger":{"MetricName":"GuardDuty finding","Namespace":"AWS/GuardDuty"},"AlarmName":"GuardDuty: <type>","AlarmDescription":"<title> (severity <sev>, region <region>)","NewStateReason":"<desc> Finding id <id>."}
    EOT
  }
}

import {
  to = aws_cloudwatch_event_target.guardduty_findings
  id = "guardduty-findings-to-alerts/alerts-topic"
}

data "aws_iam_policy_document" "alert_topic" {
  policy_id = "__default_policy_ID"

  statement {
    sid = "__default_statement_ID"
    principals {
      type        = "AWS"
      identifiers = ["*"]
    }
    actions = [
      "SNS:GetTopicAttributes",
      "SNS:SetTopicAttributes",
      "SNS:AddPermission",
      "SNS:RemovePermission",
      "SNS:DeleteTopic",
      "SNS:Subscribe",
      "SNS:ListSubscriptionsByTopic",
      "SNS:Publish",
      "SNS:Receive",
    ]
    resources = [data.aws_sns_topic.alert.arn]
    condition {
      test     = "StringEquals"
      variable = "AWS:SourceOwner"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }

  statement {
    sid = "AWSBudgets-notification-1"
    principals {
      type        = "Service"
      identifiers = ["budgets.amazonaws.com"]
    }
    actions   = ["SNS:Publish"]
    resources = [data.aws_sns_topic.alert.arn]
  }

  statement {
    sid = "EventBridgeGuardDutyFindings"
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
    actions   = ["SNS:Publish"]
    resources = [data.aws_sns_topic.alert.arn]
    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_cloudwatch_event_rule.guardduty_findings.arn]
    }
  }
}

resource "aws_sns_topic_policy" "alert" {
  arn    = data.aws_sns_topic.alert.arn
  policy = data.aws_iam_policy_document.alert_topic.json
}

import {
  to = aws_sns_topic_policy.alert
  id = data.aws_sns_topic.alert.arn
}
