data "aws_sns_topic" "alert" {
  name = "CompilerExplorerAlert"
}

# Everything that should reach a person publishes to this topic: its subscribers are the Discord
# relay and the on-call integration (see grafana/oncall.tf).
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
    sid = "EventBridgeRules"
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
    actions   = ["SNS:Publish"]
    resources = [data.aws_sns_topic.alert.arn]
    # Any rule in this account: not every rule that alerts is defined in this repository.
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:aws:events:us-east-1:${data.aws_caller_identity.current.account_id}:rule/*"]
    }
  }

  # Cost Anomaly Detection
  statement {
    sid = "AWSAnomalyDetectionSNSPublishingPermissions"
    principals {
      type        = "Service"
      identifiers = ["costalerts.amazonaws.com"]
    }
    actions   = ["SNS:Publish"]
    resources = [data.aws_sns_topic.alert.arn]
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_sns_topic_policy" "alert" {
  arn    = data.aws_sns_topic.alert.arn
  policy = data.aws_iam_policy_document.alert_topic.json
}

# Tell us when any one AWS service costs $100 or more above what is expected.
resource "aws_ce_anomaly_monitor" "services" {
  name              = "AWS services 100usd anomaly"
  monitor_type      = "DIMENSIONAL"
  monitor_dimension = "SERVICE"
}

resource "aws_ce_anomaly_subscription" "services" {
  name             = "AWS services 100usd anomaly"
  frequency        = "IMMEDIATE"
  monitor_arn_list = [aws_ce_anomaly_monitor.services.arn]

  subscriber {
    type    = "SNS"
    address = data.aws_sns_topic.alert.arn
  }

  threshold_expression {
    dimension {
      key           = "ANOMALY_TOTAL_IMPACT_ABSOLUTE"
      match_options = ["GREATER_THAN_OR_EQUAL"]
      values        = ["100.0"]
    }
  }

  depends_on = [aws_sns_topic_policy.alert]
}

# These bring the hand-made monitor and subscription into state. Remove once applied.
import {
  to = aws_ce_anomaly_monitor.services
  id = "arn:aws:ce::${data.aws_caller_identity.current.account_id}:anomalymonitor/1c620aa5-0616-4e62-a04e-0210c122a7dd"
}

import {
  to = aws_ce_anomaly_subscription.services
  id = "arn:aws:ce::${data.aws_caller_identity.current.account_id}:anomalysubscription/0b134453-cdda-46df-a673-9ad583b7df93"
}

locals {
  approx_monthly_budget = 3000
  alert_every           = 250
}

resource "aws_cloudwatch_metric_alarm" "resp_90ile_15m_too_slow" {
  alarm_name          = "SiteTooSlow"
  alarm_description   = "Monitor site response time, 90%ile being too slow"
  evaluation_periods  = 2
  datapoints_to_alarm = 2
  threshold           = 4
  metric_name         = "TargetResponseTime"
  namespace           = "AWS/ApplicationELB"
  extended_statistic  = "p90"
  period              = 15 * 60

  dimensions = {
    LoadBalancer = aws_alb.GccExplorerApp.arn_suffix
  }
  comparison_operator = "GreaterThanThreshold"
  alarm_actions       = [data.aws_sns_topic.alert.arn]
}

resource "aws_cloudwatch_metric_alarm" "spending_alert" {
  count               = local.approx_monthly_budget * 2 / local.alert_every
  alarm_name          = "Budget_${(count.index + 1) * local.alert_every}"
  alarm_description   = "We've now spent ${"$"}${(count.index + 1) * local.alert_every}"
  threshold           = (count.index + 1) * local.alert_every
  period              = 6 * 60 * 60
  evaluation_periods  = 1
  namespace           = "AWS/Billing"
  metric_name         = "EstimatedCharges"
  statistic           = "Maximum"
  comparison_operator = "GreaterThanThreshold"
  dimensions = {
    Currency = "USD"
  }
  alarm_actions = [data.aws_sns_topic.alert.arn]
}

resource "aws_cloudwatch_metric_alarm" "budget_hit" {
  alarm_name          = "BudgetHit"
  alarm_description   = "We've hit the budget"
  threshold           = local.approx_monthly_budget
  period              = 6 * 60 * 60
  evaluation_periods  = 1
  namespace           = "AWS/Billing"
  metric_name         = "EstimatedCharges"
  comparison_operator = "GreaterThanThreshold"
  statistic           = "Maximum"
  dimensions = {
    Currency = "USD"
  }
  alarm_actions = [data.aws_sns_topic.alert.arn]
}

resource "aws_cloudwatch_metric_alarm" "bankrupcy" {
  alarm_name          = "EmergencyBillingAlert"
  alarm_description   = "Is Matt about to have to sell his house?"
  threshold           = local.approx_monthly_budget * 1.5
  period              = 6 * 60 * 60
  evaluation_periods  = 1
  namespace           = "AWS/Billing"
  metric_name         = "EstimatedCharges"
  comparison_operator = "GreaterThanThreshold"
  statistic           = "Maximum"
  dimensions = {
    Currency = "USD"
  }
  alarm_actions = [data.aws_sns_topic.alert.arn]
}

resource "aws_cloudwatch_metric_alarm" "cloudfront_high_5xx" {
  for_each = {
    "godbolt.org" = aws_cloudfront_distribution.ce-godbolt-org,
    #    "compiler-explorer.com" = aws_cloudfront_distribution.compiler-explorer-com,
    "godbo.lt"   = aws_cloudfront_distribution.godbo-lt,
    "ce.cdn.net" = aws_cloudfront_distribution.static-ce-cdn-net
  }
  alarm_name          = "High5xx_${each.key}"
  alarm_description   = "Unnacceptable level of 5xx errors on ${each.key} (once we have enough actual queries)"
  evaluation_periods  = 4
  datapoints_to_alarm = 4
  threshold           = 3

  metric_query {
    id          = "errors_once_over_threshold"
    expression  = "IF(total_requests_per_5m > 100, error_rate, 0)"
    label       = "Error rate (assuming we have enough traffic)"
    return_data = true
  }

  metric_query {
    id = "error_rate"
    metric {
      metric_name = "5xxErrorRate"
      namespace   = "AWS/CloudFront"
      stat        = "Average"
      period      = 5 * 60
      dimensions = {
        DistributionId = each.value.id
        Region         = "Global"
      }
    }
  }

  metric_query {
    id = "total_requests_per_5m"
    metric {
      metric_name = "Requests"
      namespace   = "AWS/CloudFront"
      stat        = "Sum"
      period      = 5 * 60
      dimensions = {
        DistributionId = each.value.id
        Region         = "Global"
      }
    }
  }

  comparison_operator = "GreaterThanOrEqualToThreshold"
  alarm_actions       = [data.aws_sns_topic.alert.arn]
}


resource "aws_cloudwatch_metric_alarm" "traffic" {
  alarm_name          = "TrafficAnomaly"
  alarm_description   = "A traffic anomaly was detected (too much or too little)"
  evaluation_periods  = 10
  datapoints_to_alarm = 7
  threshold_metric_id = "e1"

  metric_query {
    id          = "e1"
    expression  = "ANOMALY_DETECTION_BAND(m1,10)"
    label       = "RequestCount (Expected)"
    return_data = true
  }

  metric_query {
    id          = "m1"
    return_data = true
    metric {
      metric_name = "RequestCount"
      namespace   = "AWS/ApplicationELB"
      period      = 5 * 60
      stat        = "Sum"
      dimensions = {
        LoadBalancer = aws_alb.GccExplorerApp.arn_suffix
      }
    }
  }

  comparison_operator = "LessThanLowerOrGreaterThanUpperThreshold"
  alarm_actions       = [data.aws_sns_topic.alert.arn]
}

resource "aws_cloudwatch_metric_alarm" "high_traffic" {
  alarm_name          = "Traffic"
  alarm_description   = "A high amount of traffic: did we just get slashdotted?"
  evaluation_periods  = 3
  datapoints_to_alarm = 3
  threshold           = 7500
  metric_name         = "RequestCount"
  namespace           = "AWS/ApplicationELB"
  statistic           = "Sum"
  period              = 5 * 60

  dimensions = {
    LoadBalancer = aws_alb.GccExplorerApp.arn_suffix
  }
  comparison_operator = "GreaterThanOrEqualToThreshold"
  alarm_actions       = [data.aws_sns_topic.alert.arn]
}

resource "aws_cloudwatch_metric_alarm" "efs_burst_credit" {
  alarm_name         = "EFS burst credit"
  alarm_description  = "Making sure we have lots of EFS performance in the bank"
  evaluation_periods = 1
  period             = 60
  namespace          = "AWS/EFS"
  metric_name        = "BurstCreditBalance"
  statistic          = "Minimum"
  dimensions = {
    FileSystemId = aws_efs_file_system.fs-db4c8192.id
  }
  threshold           = 20000000000
  comparison_operator = "LessThanOrEqualToThreshold"
  alarm_actions       = [data.aws_sns_topic.alert.arn]
}

# This alarm prevents false positives from CloudWatch metric math inconsistent handling
# of missing data in conditional expressions. The original DATAPOINT_COUNT() approach
# failed because CloudWatch would still return 0 instead of missing when one metric
# had data and another didn't, triggering false alarms. Using FILL(metric, REPEAT)
# ensures we always have values by using the last known value when data is temporarily
# missing due to metric collection gaps or brief scaling events. This approach is more
# robust than conditional expressions for handling CloudWatch's quirky missing data
# behavior while still detecting genuine issues when both ASGs persistently stop
# reporting (since REPEAT will eventually become stale and indicate a real problem).
resource "aws_cloudwatch_metric_alarm" "no_nodes_blue_green" {
  for_each = {
    "Prod"        = module.prod_blue_green.asg_names
    "WinProd"     = module.winprod_blue_green.asg_names
    "Gpu"         = module.gpu_blue_green.asg_names
    "Aarch64Prod" = module.aarch64prod_blue_green.asg_names
    "ProfileProd" = module.profileprod_blue_green.asg_names
  }
  alarm_name          = "NoHealthy${each.key}Nodes"
  alarm_description   = "Ensure there's at least one healthy node in ${lower(each.key)} (blue-green)"
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  alarm_actions       = [data.aws_sns_topic.alert.arn]

  metric_query {
    id          = "total_healthy_instances"
    expression  = "FILL(blue_instances, REPEAT) + FILL(green_instances, REPEAT)"
    label       = "Total Healthy Instances (Blue + Green)"
    return_data = true
  }

  metric_query {
    id = "blue_instances"
    metric {
      metric_name = "GroupInServiceInstances"
      namespace   = "AWS/AutoScaling"
      stat        = "Minimum"
      period      = 60
      dimensions = {
        AutoScalingGroupName = each.value["blue"]
      }
    }
  }

  metric_query {
    id = "green_instances"
    metric {
      metric_name = "GroupInServiceInstances"
      namespace   = "AWS/AutoScaling"
      stat        = "Minimum"
      period      = 60
      dimensions = {
        AutoScalingGroupName = each.value["green"]
      }
    }
  }
}

moved {
  from = aws_cloudwatch_metric_alarm.no_prod_nodes_blue_green
  to   = aws_cloudwatch_metric_alarm.no_nodes_blue_green["Prod"]
}

# The non-browser rate limit exempts HTTP libraries, so this should never fire.
resource "aws_cloudwatch_metric_alarm" "waf_http_library_blocked" {
  alarm_name         = "WafBlockedHttpLibrary"
  alarm_description  = "The WAF blocked a request from a recognised HTTP library, which the non-browser rate limit is meant to exempt"
  evaluation_periods = 1
  period             = 60
  namespace          = "AWS/WAFV2"
  metric_name        = "BlockedRequests"
  statistic          = "Maximum"
  dimensions = {
    WebACL         = aws_wafv2_web_acl.compiler-explorer.name
    LabelNamespace = "awswaf:managed:aws:bot-control:bot:category"
    LabelName      = "http_library"
  }

  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [data.aws_sns_topic.alert.arn]
}

resource "aws_cloudwatch_metric_alarm" "waf_throttled" {
  alarm_name         = "WafIsThrottling"
  alarm_description  = "We're seeing some amount of WAF client throttling, which may indicate a DoS or a WAF rate limit too low"
  evaluation_periods = 1
  period             = 60
  namespace          = "AWS/WAFV2"
  metric_name        = "BlockedRequests"
  statistic          = "Maximum"
  dimensions = {
    WebACL = aws_wafv2_web_acl.compiler-explorer.name
    Rule   = local.deny_rate_limit_name_metric_name
  }

  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  alarm_actions       = [data.aws_sns_topic.alert.arn]
}

# A throttled write to events-connections is a subscription that was never stored, and the
# events API is one-way: the 501 it produces is discarded, so ce-router queues the compile
# believing it subscribed and the caller waits out the full 60s deadline for a result that
# can never be delivered. Nothing else reports this - it was found by grepping Lambda logs
# after the fact - so alarm on any throttling at all rather than on a rate.
#
# WriteThrottleEvents rather than ThrottledRequests: during a load test that threw ~12,000
# throttles a minute, ThrottledRequests published nothing while this metric published all of
# them. Throttle metrics are only emitted when non-zero, hence treat_missing_data.
resource "aws_cloudwatch_metric_alarm" "events_connections_write_throttled" {
  alarm_name         = "EventsConnectionsWriteThrottled"
  alarm_description  = "events-connections is throttling writes: compilation subscriptions are being silently dropped"
  evaluation_periods = 1
  period             = 60
  namespace          = "AWS/DynamoDB"
  metric_name        = "WriteThrottleEvents"
  statistic          = "Sum"
  dimensions = {
    TableName = aws_dynamodb_table.events-connections.name
  }
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [data.aws_sns_topic.alert.arn]
  ok_actions          = [data.aws_sns_topic.alert.arn]
}

resource "aws_cloudwatch_metric_alarm" "events_connections_gsi_write_throttled" {
  alarm_name         = "EventsConnectionsIndexWriteThrottled"
  alarm_description  = "SubscriptionIndex is throttling writes, which also throttles the base table"
  evaluation_periods = 1
  period             = 60
  namespace          = "AWS/DynamoDB"
  metric_name        = "WriteThrottleEvents"
  statistic          = "Sum"
  dimensions = {
    TableName                = aws_dynamodb_table.events-connections.name
    GlobalSecondaryIndexName = "SubscriptionIndex"
  }
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [data.aws_sns_topic.alert.arn]
  ok_actions          = [data.aws_sns_topic.alert.arn]
}
