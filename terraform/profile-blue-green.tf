# Profile environments: dedicated hosts that run benchmarks (and later perf) for the other
# environments, one job per host (compiler-explorer/compiler-explorer#9731). They are execution
# workers like the aarch64 environments: prod and staging push executions for the
# amd64-linux-profile triple onto a queue here, and a profile host pops it, runs it and answers over
# the events websocket. There are no compilers on these hosts.

module "profileprod_blue_green" {
  source = "./modules/blue_green"

  environment               = "profileprod"
  vpc_id                    = module.ce_network.vpc.id
  launch_template_id        = aws_launch_template.ce["profileprod"].id
  subnets                   = local.subnets
  asg_max_size              = 4
  initial_desired_capacity  = 0
  health_check_grace_period = local.grace_period
  default_cooldown          = local.cooldown
  enabled_metrics           = local.common_enabled_metrics
  initial_active_color      = "blue"

  # The first host is on demand, so there is always one that a spot reclaim cannot take away; any
  # more are spot. A single instance type, so every result comes from the same hardware.
  use_mixed_instances_policy               = true
  on_demand_base_capacity                  = 1
  on_demand_percentage_above_base_capacity = 0
  spot_allocation_strategy                 = "price-capacity-optimized"
  mixed_instances_overrides                = [{ instance_type = "c8i.xlarge" }]

  enable_autoscaling_policy = false
}

module "profilestaging_blue_green" {
  source = "./modules/blue_green"

  environment               = "profilestaging"
  vpc_id                    = module.ce_network.vpc.id
  launch_template_id        = aws_launch_template.ce["profilestaging"].id
  subnets                   = local.subnets
  asg_max_size              = 2
  initial_desired_capacity  = 0
  health_check_grace_period = local.grace_period
  default_cooldown          = local.cooldown
  enabled_metrics           = local.common_enabled_metrics
  initial_active_color      = "blue"

  use_mixed_instances_policy               = true
  on_demand_base_capacity                  = 0
  on_demand_percentage_above_base_capacity = 0
  spot_allocation_strategy                 = "price-capacity-optimized"
  mixed_instances_overrides                = [{ instance_type = "c8i.xlarge" }]

  enable_autoscaling_policy = false
}

# A benchmark nobody is waiting for any more is worth nothing: the caller gives up after its
# execution timeout. Keep messages only briefly, so a backlog from an outage is not run for nobody.
resource "aws_sqs_queue" "prod-execqueue-amd64-linux-profile" {
  name                        = "prod-execqueue-amd64-linux-profile.fifo"
  fifo_queue                  = true
  content_based_deduplication = false
  message_retention_seconds   = 300
}

resource "aws_sqs_queue" "staging-execqueue-amd64-linux-profile" {
  name                        = "staging-execqueue-amd64-linux-profile.fifo"
  fifo_queue                  = true
  content_based_deduplication = false
  message_retention_seconds   = 300
}

# Advertises the triple to the environments that push to these queues. Remove a row to stop them
# sending benchmarks here; with the row gone they report the environment as unavailable.
resource "aws_dynamodb_table_item" "prod-remote-exec-archs-profile" {
  table_name = aws_dynamodb_table.prod-remote-exec-archs.name
  hash_key   = aws_dynamodb_table.prod-remote-exec-archs.hash_key
  item       = jsonencode({ triple = { S = "amd64-linux-profile" } })
}

resource "aws_dynamodb_table_item" "staging-remote-exec-archs-profile" {
  table_name = aws_dynamodb_table.staging-remote-exec-archs.name
  hash_key   = aws_dynamodb_table.staging-remote-exec-archs.hash_key
  item       = jsonencode({ triple = { S = "amd64-linux-profile" } })
}

locals {
  profile_scaling = {
    profileprod-blue     = { asg = module.profileprod_blue_green.blue_asg_name, queue = aws_sqs_queue.prod-execqueue-amd64-linux-profile.name }
    profileprod-green    = { asg = module.profileprod_blue_green.green_asg_name, queue = aws_sqs_queue.prod-execqueue-amd64-linux-profile.name }
    profilestaging-blue  = { asg = module.profilestaging_blue_green.blue_asg_name, queue = aws_sqs_queue.staging-execqueue-amd64-linux-profile.name }
    profilestaging-green = { asg = module.profilestaging_blue_green.green_asg_name, queue = aws_sqs_queue.staging-execqueue-amd64-linux-profile.name }
  }
}

# Each host runs one benchmark at a time, so scale out as soon as there is more than one waiting
# per host.
resource "aws_autoscaling_policy" "profile" {
  for_each = local.profile_scaling

  lifecycle {
    create_before_destroy = true
  }

  autoscaling_group_name    = each.value.asg
  name                      = "${each.key}-mq-tracker"
  policy_type               = "TargetTrackingScaling"
  estimated_instance_warmup = local.cooldown

  target_tracking_configuration {
    target_value = 1
    customized_metric_specification {
      metrics {
        label = "Get the queue size (the number of messages waiting to be processed)"
        id    = "m1"
        metric_stat {
          metric {
            namespace   = "AWS/SQS"
            metric_name = "ApproximateNumberOfMessagesVisible"
            dimensions {
              name  = "QueueName"
              value = each.value.queue
            }
          }
          stat = "Sum"
        }
        return_data = false
      }
      metrics {
        label = "Get the group size (the number of InService instances)"
        id    = "m2"
        metric_stat {
          metric {
            namespace   = "AWS/AutoScaling"
            metric_name = "GroupInServiceInstances"
            dimensions {
              name  = "AutoScalingGroupName"
              value = each.value.asg
            }
          }
          stat = "Average"
        }
        return_data = false
      }
      # With no hosts m1 / m2 has no value, so target tracking would never start the first one.
      metrics {
        label       = "Calculate the backlog per instance"
        id          = "e1"
        expression  = "IF(FILL(m2, 0) > 0, m1 / FILL(m2, 0), m1)"
        return_data = true
      }
    }
  }
}

# Profile hosts get their own role rather than CompilerExplorerRole: they run user code under perf,
# so they get only what an execution worker needs to boot and take work.
resource "aws_iam_role" "CeProfileRole" {
  name               = "CeProfileRole"
  description        = "Compiler Explorer profile (benchmark) execution worker"
  assume_role_policy = data.aws_iam_policy_document.InstanceAssumeRolePolicy.json
}

resource "aws_iam_instance_profile" "CeProfileRole" {
  name = "CeProfileRole"
  role = aws_iam_role.CeProfileRole.name
}

data "aws_iam_policy_document" "CeProfileWorker" {
  statement {
    sid     = "TakeProfileExecutions"
    actions = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:ChangeMessageVisibility"]
    resources = [
      aws_sqs_queue.prod-execqueue-amd64-linux-profile.arn,
      aws_sqs_queue.staging-execqueue-amd64-linux-profile.arn,
    ]
  }
  statement {
    sid       = "FetchPackagedExecutables"
    actions   = ["s3:GetObject"]
    resources = ["arn:aws:s3:::storage.godbolt.org/cache/*"]
  }
  # Only the parameters init/start.sh and the server read at start-up, not every CE secret.
  statement {
    sid     = "ReadStartupParameters"
    actions = ["ssm:GetParameter", "ssm:GetParameters"]
    resources = [
      "arn:aws:ssm:us-east-1:052730242331:parameter/compiler-explorer/logDestHost",
      "arn:aws:ssm:us-east-1:052730242331:parameter/compiler-explorer/logDestPort",
      "arn:aws:ssm:us-east-1:052730242331:parameter/compiler-explorer/sentryDsn",
    ]
  }
}

resource "aws_iam_policy" "CeProfileWorker" {
  name        = "CeProfileWorker"
  description = "What a profile execution worker needs: its queues, packaged executables, start-up parameters"
  policy      = data.aws_iam_policy_document.CeProfileWorker.json
}

resource "aws_iam_role_policy_attachment" "CeProfileRole_attach_CeProfileWorker" {
  role       = aws_iam_role.CeProfileRole.name
  policy_arn = aws_iam_policy.CeProfileWorker.arn
}

resource "aws_iam_role_policy_attachment" "CeProfileRole_attach_ReadS3Minimal" {
  role       = aws_iam_role.CeProfileRole.name
  policy_arn = aws_iam_policy.ReadS3Minimal.arn
}

resource "aws_iam_role_policy_attachment" "CeProfileRole_attach_CloudWatchAgentServerPolicy" {
  role       = aws_iam_role.CeProfileRole.name
  policy_arn = data.aws_iam_policy.CloudWatchAgentServerPolicy.arn
}
