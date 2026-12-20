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

  templates {
    # Without this, everything that is not a CloudWatch alarm shares one (empty) key and is folded
    # into whichever such alert is already open.
    grouping_key = "{{ payload.AlarmName or payload.anomalyId or payload.Instance or payload.message or 'other' }}"
    web {
      title   = local.oncall_title
      message = local.oncall_message
    }
    mobile_app {
      title   = local.oncall_title
      message = local.oncall_message
    }
    email {
      title   = local.oncall_title
      message = local.oncall_message
    }
    sms {
      title = local.oncall_title
    }
    phone_call {
      title = local.oncall_title
    }
  }
}

# Three kinds of message arrive on the topic, and only the first is what the integration expects
# out of the box: CloudWatch alarms (GuardDuty findings are reshaped to look like one), cost
# anomalies, and the instance-terminated notices from our own lambda.
locals {
  oncall_title = trimspace(<<-EOT
    {% if payload.AlarmName %}{{ payload.AlarmName }}{% elif payload.anomalyId %}Cost anomaly: {{ payload.dimensionalValue }}, {{ payload.impact.totalImpact }} USD over{% elif payload.ElbInstanceType %}Instance {{ payload.Instance }}: {{ payload.ElbInstanceType }}{% else %}{{ payload.message or 'Alert' }}{% endif %}
  EOT
  )
  oncall_message = trimspace(<<-EOT
    {% if payload.AlarmName %}{{ payload.AlarmDescription }}
    {{ payload.NewStateReason }}{% elif payload.anomalyId %}Expected {{ payload.impact.totalExpectedSpend }} USD, actual {{ payload.impact.totalActualSpend }} USD.
    {{ payload.anomalyDetailsLink }}{% elif payload.ElbInstanceType %}{{ payload.Environment }}: {{ payload.Cause }}{% else %}{{ payload | tojson_pretty }}{% endif %}
  EOT
  )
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
