# On-call paging (Grafana IRM). Everything published to the AWS alerts topic also arrives here,
# and the escalation chain decides who is told. How each person is told (app push, SMS, call)
# is their own setting in IRM and is not managed here.

data "aws_sns_topic" "alert" {
  name = "CompilerExplorerAlert"
}

data "grafana_oncall_user" "matt" {
  username = "mattgodbolt"
}

resource "grafana_oncall_escalation_chain" "admins" {
  name = "Matt"
}

resource "grafana_oncall_escalation" "notify_admins" {
  escalation_chain_id = grafana_oncall_escalation_chain.admins.id
  type                = "notify_persons"
  persons_to_notify   = [data.grafana_oncall_user.matt.id]
  position            = 0
}

resource "grafana_oncall_integration" "sns" {
  name = "Compiler Explorer SNS"
  type = "amazon_sns"
  default_route {
    escalation_chain_id = grafana_oncall_escalation_chain.admins.id
  }
}

# The integration's link is a secret (anyone holding it can raise alerts), so it is never written
# down: the subscription takes it straight from the integration.
resource "aws_sns_topic_subscription" "alerts_to_oncall" {
  topic_arn = data.aws_sns_topic.alert.arn
  protocol  = "https"
  endpoint  = grafana_oncall_integration.sns.link
}

# These bring what was first set up by hand into state. Remove once applied.
import {
  to = grafana_oncall_escalation_chain.admins
  id = "FZFWAKHRYJGHE"
}

import {
  to = grafana_oncall_escalation.notify_admins
  id = "EHDPN5LME5L9U"
}

import {
  to = grafana_oncall_integration.sns
  id = "CVR343NBF96ZU"
}

import {
  to = aws_sns_topic_subscription.alerts_to_oncall
  id = "${data.aws_sns_topic.alert.arn}:e7c46e71-f234-42c8-b432-70f018bc1764"
}
