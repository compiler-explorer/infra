variable "prod_queue_scaling" {
  description = <<-EOT
    Scale prod's compilation fleet on SQS queue metrics instead of CPU.

    true (the default, and what prod runs): the queue policies below exist and the module's
    cpu-tracker policy does not. false: the reverse, which is the revert.

    Flipping this is the whole switch, and the whole revert. Both directions are one targeted
    apply; see docs/ce-router-cutover-checklist.md for the commands. Neither direction moves
    desired capacity on its own - removing a target tracking policy leaves the fleet where it
    is and simply stops adjusting it, so the switch is a change of control loop rather than a
    change of size.
  EOT
  type        = bool
  default     = true
}

# Blue-Green deployment infrastructure for Production environment
# Uses the blue_green module to create matching blue and green infrastructure
#
# NOTE: This creates the blue-green infrastructure but production traffic
# still flows through the old prod-mixed ASG. To migrate:
# 1. Apply this terraform to create the blue-green resources
# 2. Test the blue-green module thoroughly with beta
# 3. Follow migration steps in docs/blue_green_deployment_strategy.md
# 4. Update alb.tf to use blue-green target groups
# 5. Remove the old prod-mixed ASG from asg-amd64.tf

module "prod_blue_green" {
  source = "./modules/blue_green"

  environment               = "prod"
  vpc_id                    = module.ce_network.vpc.id
  launch_template_id        = aws_launch_template.ce["prod"].id
  subnets                   = local.subnets
  asg_max_size              = 40
  initial_desired_capacity  = 0
  health_check_grace_period = local.grace_period
  default_cooldown          = local.cooldown
  enabled_metrics           = local.common_enabled_metrics
  initial_active_color      = "blue"

  # Mixed instances configuration for production
  use_mixed_instances_policy               = true
  on_demand_base_capacity                  = 0
  on_demand_percentage_above_base_capacity = 0
  spot_allocation_strategy                 = "price-capacity-optimized"

  mixed_instances_overrides = [
    { instance_type = "m5zn.large" },
    { instance_type = "m5.large" },
    { instance_type = "m5n.large" },
    { instance_type = "m5d.large" },
    { instance_type = "m5a.large" },
    { instance_type = "m5ad.large" },
    { instance_type = "m6a.large" },
    { instance_type = "m6i.large" },
    { instance_type = "m6id.large" },
    { instance_type = "m6in.large" },
    { instance_type = "m7i-flex.large" },
    { instance_type = "m7i.large" },
    { instance_type = "m5dn.large" },
    { instance_type = "r6a.large" },
    { instance_type = "i3.large" },
    { instance_type = "i4i.large" }
  ]

  # CPU tracking, and the thing the queue-depth and slot-utilisation policies below replace. The
  # two are mutually exclusive by design: prod serves almost no web traffic - static content is
  # on S3 behind CloudFront and the rest is cached - so once compilation goes through SQS, CPU
  # is measuring the same work the queue metrics measure, only later.
  enable_autoscaling_policy = !var.prod_queue_scaling
  autoscaling_target_cpu    = 25.0
}

# Queue-based scaling for prod, replacing CPU tracking. Present only when prod_queue_scaling is
# true; the module's cpu-tracker policy is present only when it is false.
#
# Targets come from replaying Friday 2026-09-25's real prod traffic (mean 149 compiles/min,
# peak 473) through both policies: a rate target of 20 gives a mean fleet of 9.8 against the
# 9.7 prod actually ran that day, peaks at 24 against an actual 18, and drops nothing, on that
# day or against a synthetic five-fold twenty-minute spike. The same settings were then run
# against real load on beta, where they scaled 1 -> 5 exactly as predicted.
resource "aws_autoscaling_policy" "prod_blue_compilation_scaling" {
  count = var.prod_queue_scaling ? 1 : 0
  lifecycle {
    create_before_destroy = true
  }

  autoscaling_group_name = module.prod_blue_green.blue_asg_name
  name                   = "prod-compilation-queue-tracker-blue"
  policy_type            = "TargetTrackingScaling"
  # An instance is not serving until the ASG calls it healthy at health_check_grace_period, so
  # counting it sooner flatters every per-instance figure. Matches the module's CPU policy.
  estimated_instance_warmup = local.grace_period + 30

  target_tracking_configuration {
    # A backlog worth roughly fifteen seconds of one instance's work. At 2 this policy was
    # wildly overeager - replaying a real Friday through it asked for 40 instances for a peak
    # needing four, because two messages per instance is about a second of work and any blip
    # cleared it. Its job is to be the safety net the slot-utilisation policy falls back on, not to
    # set the fleet size.
    target_value = 15
    customized_metric_specification {
      metrics {
        label = "Get the queue size (the number of compilation messages waiting to be processed)"
        id    = "m1"
        metric_stat {
          metric {
            namespace   = "AWS/SQS"
            metric_name = "ApproximateNumberOfMessagesVisible"
            dimensions {
              name  = "QueueName"
              value = module.prod_blue_green.sqs_queue_blue_name
            }
          }
          # A gauge - the depth at a moment - so Maximum is the statistic that means something.
          # Sum happens to agree while SQS emits one datapoint per period, and would quietly
          # stop agreeing if the period changed.
          stat = "Maximum"
        }
        return_data = false
      }
      metrics {
        label = "Instances that can actually take work, which is not the same as InService: an instance joins the group about forty seconds after launch but cannot serve until the application is up, roughly four minutes later. Counting those flatters the metric during exactly the window when the backlog is growing."
        id    = "m2"
        metric_stat {
          metric {
            namespace   = "AWS/ApplicationELB"
            metric_name = "HealthyHostCount"
            dimensions {
              name  = "LoadBalancer"
              value = aws_alb.GccExplorerApp.arn_suffix
            }
            dimensions {
              name  = "TargetGroup"
              value = module.prod_blue_green.target_group_arn_suffixes["blue"]
            }
          }
          # Every availability zone reports the full target count, so Sum multiplies by the
          # number of zones - it read 25 for a five-instance fleet. Maximum is the true count
          # and tolerates a zone publishing late.
          stat = "Maximum"
        }
        return_data = false
      }
      metrics {
        label       = "Backlog per instance, or the raw backlog when this colour has none yet"
        id          = "e1"
        expression  = "IF(m2 > 0, (m1 + 1) / m2, m1 + 1)"
        return_data = true
      }
    }
  }
}

resource "aws_autoscaling_policy" "prod_green_compilation_scaling" {
  count = var.prod_queue_scaling ? 1 : 0
  lifecycle {
    create_before_destroy = true
  }

  autoscaling_group_name = module.prod_blue_green.green_asg_name
  name                   = "prod-compilation-queue-tracker-green"
  policy_type            = "TargetTrackingScaling"
  # An instance is not serving until the ASG calls it healthy at health_check_grace_period, so
  # counting it sooner flatters every per-instance figure. Matches the module's CPU policy.
  estimated_instance_warmup = local.grace_period + 30

  target_tracking_configuration {
    # A backlog worth roughly fifteen seconds of one instance's work. At 2 this policy was
    # wildly overeager - replaying a real Friday through it asked for 40 instances for a peak
    # needing four, because two messages per instance is about a second of work and any blip
    # cleared it. Its job is to be the safety net the slot-utilisation policy falls back on, not to
    # set the fleet size.
    target_value = 15
    customized_metric_specification {
      metrics {
        label = "Get the queue size (the number of compilation messages waiting to be processed)"
        id    = "m1"
        metric_stat {
          metric {
            namespace   = "AWS/SQS"
            metric_name = "ApproximateNumberOfMessagesVisible"
            dimensions {
              name  = "QueueName"
              value = module.prod_blue_green.sqs_queue_green_name
            }
          }
          # A gauge - the depth at a moment - so Maximum is the statistic that means something.
          # Sum happens to agree while SQS emits one datapoint per period, and would quietly
          # stop agreeing if the period changed.
          stat = "Maximum"
        }
        return_data = false
      }
      metrics {
        label = "Instances that can actually take work, which is not the same as InService: an instance joins the group about forty seconds after launch but cannot serve until the application is up, roughly four minutes later. Counting those flatters the metric during exactly the window when the backlog is growing."
        id    = "m2"
        metric_stat {
          metric {
            namespace   = "AWS/ApplicationELB"
            metric_name = "HealthyHostCount"
            dimensions {
              name  = "LoadBalancer"
              value = aws_alb.GccExplorerApp.arn_suffix
            }
            dimensions {
              name  = "TargetGroup"
              value = module.prod_blue_green.target_group_arn_suffixes["green"]
            }
          }
          # Every availability zone reports the full target count, so Sum multiplies by the
          # number of zones - it read 25 for a five-instance fleet. Maximum is the true count
          # and tolerates a zone publishing late.
          stat = "Maximum"
        }
        return_data = false
      }
      metrics {
        label       = "Backlog per instance, or the raw backlog when this colour has none yet"
        id          = "e1"
        expression  = "IF(m2 > 0, (m1 + 1) / m2, m1 + 1)"
        return_data = true
      }
    }
  }
}

# Slot-utilisation scaling, alongside the queue-depth policies above: the ASG follows whichever asks for more.
resource "aws_autoscaling_policy" "prod_blue_slot_utilisation_scaling" {
  count = var.prod_queue_scaling ? 1 : 0
  lifecycle {
    create_before_destroy = true
  }

  autoscaling_group_name    = module.prod_blue_green.blue_asg_name
  name                      = "prod-slot-utilisation-tracker-blue"
  policy_type               = "TargetTrackingScaling"
  estimated_instance_warmup = local.grace_period + 30

  target_tracking_configuration {
    # Percentage of this colour's compile slots in use.
    target_value = 30

    customized_metric_specification {
      metrics {
        label = "Seconds of compile-slot time in use across this colour's instances"
        id    = "busy"
        metric_stat {
          metric {
            namespace   = "CompilerExplorer"
            metric_name = "SlotBusySeconds"
            dimensions {
              name  = "Environment"
              value = "prod"
            }
            dimensions {
              name  = "Color"
              value = "blue"
            }
            dimensions {
              name  = "Pool"
              value = "compile"
            }
          }
          stat = "Sum"
        }
        return_data = false
      }
      metrics {
        label = "Seconds of compile-slot time available across this colour's instances"
        id    = "available"
        metric_stat {
          metric {
            namespace   = "CompilerExplorer"
            metric_name = "SlotAvailableSeconds"
            dimensions {
              name  = "Environment"
              value = "prod"
            }
            dimensions {
              name  = "Color"
              value = "blue"
            }
            dimensions {
              name  = "Pool"
              value = "compile"
            }
          }
          stat = "Sum"
        }
        return_data = false
      }
      metrics {
        label       = "Compile slot utilisation, percent"
        id          = "utilisation"
        expression  = "100 * busy / available"
        return_data = true
      }
    }
  }
}

resource "aws_autoscaling_policy" "prod_green_slot_utilisation_scaling" {
  count = var.prod_queue_scaling ? 1 : 0
  lifecycle {
    create_before_destroy = true
  }

  autoscaling_group_name    = module.prod_blue_green.green_asg_name
  name                      = "prod-slot-utilisation-tracker-green"
  policy_type               = "TargetTrackingScaling"
  estimated_instance_warmup = local.grace_period + 30

  target_tracking_configuration {
    # Percentage of this colour's compile slots in use.
    target_value = 30

    customized_metric_specification {
      metrics {
        label = "Seconds of compile-slot time in use across this colour's instances"
        id    = "busy"
        metric_stat {
          metric {
            namespace   = "CompilerExplorer"
            metric_name = "SlotBusySeconds"
            dimensions {
              name  = "Environment"
              value = "prod"
            }
            dimensions {
              name  = "Color"
              value = "green"
            }
            dimensions {
              name  = "Pool"
              value = "compile"
            }
          }
          stat = "Sum"
        }
        return_data = false
      }
      metrics {
        label = "Seconds of compile-slot time available across this colour's instances"
        id    = "available"
        metric_stat {
          metric {
            namespace   = "CompilerExplorer"
            metric_name = "SlotAvailableSeconds"
            dimensions {
              name  = "Environment"
              value = "prod"
            }
            dimensions {
              name  = "Color"
              value = "green"
            }
            dimensions {
              name  = "Pool"
              value = "compile"
            }
          }
          stat = "Sum"
        }
        return_data = false
      }
      metrics {
        label       = "Compile slot utilisation, percent"
        id          = "utilisation"
        expression  = "100 * busy / available"
        return_data = true
      }
    }
  }
}
