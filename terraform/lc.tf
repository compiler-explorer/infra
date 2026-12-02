locals {
  prod_image_id           = "ami-0f01bf0bb729c79a1"
  staging_image_id        = "ami-0f01bf0bb729c79a1"
  beta_image_id           = "ami-0f01bf0bb729c79a1"
  gpu_image_id            = "ami-04e575ca7b2688e2b"
  aarch64prod_image_id    = "ami-09883176bff915b16"
  aarch64staging_image_id = "ami-09883176bff915b16"
  profileprod_image_id    = "ami-0f01bf0bb729c79a1"
  profilestaging_image_id = "ami-0f01bf0bb729c79a1"
  winprod_image_id        = "ami-0b0826bc65a0426b3"
  winstaging_image_id     = "ami-0b0826bc65a0426b3"
  wintest_image_id        = "ami-0b0826bc65a0426b3"
  ce_router_image_id      = "ami-014d2006719a6aaac"

  launch_templates = {
    prod = {
      image_id      = local.prod_image_id
      instance_type = "c6i.large"
    }
    staging = {
      image_id      = local.staging_image_id
      instance_type = "m5.large"
    }

    beta = {
      image_id      = local.beta_image_id
      instance_type = "m5.large"
    }
    "prod-gpu" = {
      image_id      = local.gpu_image_id
      instance_type = "g4dn.xlarge"
    }
    aarch64prod = {
      image_id      = local.aarch64prod_image_id
      instance_type = "c7g.xlarge"
    }
    aarch64staging = {
      image_id      = local.aarch64staging_image_id
      instance_type = "c7g.xlarge"
    }
    # Dedicated benchmarking hosts: one thread per core, so a benchmark never shares its core
    # with another hyperthread (that cost 40-65% when the sibling was busy).
    profileprod = {
      image_id         = local.profileprod_image_id
      instance_type    = "c8i.xlarge"
      cpu_options      = { core_count = 2, threads_per_core = 1 }
      instance_profile = aws_iam_instance_profile.CeProfile["profileprod"].arn
      security_group   = aws_security_group.ProfileWorker.id
    }
    profilestaging = {
      image_id         = local.profilestaging_image_id
      instance_type    = "c8i.xlarge"
      cpu_options      = { core_count = 2, threads_per_core = 1 }
      instance_profile = aws_iam_instance_profile.CeProfile["profilestaging"].arn
      security_group   = aws_security_group.ProfileWorker.id
    }

    // Windows machines
    wintest = {
      image_id         = local.wintest_image_id
      instance_type    = "c5ad.large"
      instance_profile = aws_iam_instance_profile.CompilerExplorerWindowsRole.arn
    }
    winstaging = {
      image_id         = local.winstaging_image_id
      instance_type    = "m6i.large"
      instance_profile = aws_iam_instance_profile.CompilerExplorerWindowsRole.arn
    }
    winprod = {
      image_id         = local.winprod_image_id
      instance_type    = "m6i.large"
      instance_profile = aws_iam_instance_profile.CompilerExplorerWindowsRole.arn
    }

    // CE Router instances for compilation routing
    router = {
      image_id         = local.ce_router_image_id
      instance_type    = "t4g.medium"
      instance_profile = aws_iam_instance_profile.CeRouterRole.arn
    }
  }
}

resource "aws_launch_template" "ce" {
  for_each = local.launch_templates

  name          = "ce-${each.key}"
  description   = "${title(each.key)} launch template"
  ebs_optimized = true

  iam_instance_profile {
    arn = lookup(each.value, "instance_profile", aws_iam_instance_profile.CompilerExplorerRole.arn)
  }

  dynamic "cpu_options" {
    for_each = lookup(each.value, "cpu_options", null) == null ? [] : [each.value.cpu_options]
    content {
      core_count       = cpu_options.value.core_count
      threads_per_core = cpu_options.value.threads_per_core
    }
  }

  image_id               = each.value.image_id
  key_name               = "mattgodbolt"
  vpc_security_group_ids = [lookup(each.value, "security_group", aws_security_group.CompilerExplorer.id)]
  instance_type          = each.value.instance_type
  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
    instance_metadata_tags      = "enabled"
  }
}
