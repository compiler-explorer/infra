resource "aws_security_group" "CompilerExplorer" {
  vpc_id      = module.ce_network.vpc.id
  name        = "gcc-explorer-sg"
  description = "For the GCC explorer"
  tags = {
    Name = "CompilerExplorer"
  }
}

# It's convenient for Compiler explorer nodes to be able to do things like `git pull` and `docker pull`,
# so need to be able to talk to the outside world. Ideally they'd be locked down
# completely (with access only to admin node and the ALB); but this would make diagnosing and fixing
# issues quickly on-box very difficult.
resource "aws_security_group_rule" "CE_EgressToAll" {
  security_group_id = aws_security_group.CompilerExplorer.id
  type              = "egress"
  from_port         = 0
  to_port           = 65535
  cidr_blocks       = ["0.0.0.0/0"]
  ipv6_cidr_blocks  = ["::/0"]
  protocol          = "-1"
  description       = "Unfettered outbound access"
}

resource "aws_security_group_rule" "CE_SshFromAdminNode" {
  security_group_id        = aws_security_group.CompilerExplorer.id
  type                     = "ingress"
  from_port                = 22
  to_port                  = 22
  source_security_group_id = aws_security_group.AdminNode.id
  protocol                 = "tcp"
  description              = "Allow SSH access from the admin node only"
}

resource "aws_security_group_rule" "CE_SmbLocally" {
  security_group_id        = aws_security_group.CompilerExplorer.id
  type                     = "ingress"
  from_port                = 445
  to_port                  = 445
  source_security_group_id = aws_security_group.CompilerExplorer.id
  protocol                 = "tcp"
  description              = "Allow SMB access locally"
}

resource "aws_security_group_rule" "CE_HttpFromAlb" {
  security_group_id        = aws_security_group.CompilerExplorer.id
  type                     = "ingress"
  from_port                = 80
  to_port                  = 80
  source_security_group_id = aws_security_group.CompilerExplorerAlb.id
  protocol                 = "tcp"
  description              = "Allow HTTP access from the ALB"
}

resource "aws_security_group_rule" "CE_HttpFromAdminNode" {
  security_group_id        = aws_security_group.CompilerExplorer.id
  type                     = "ingress"
  from_port                = 80
  to_port                  = 80
  source_security_group_id = aws_security_group.AdminNode.id
  protocol                 = "tcp"
  description              = "Allow HTTP access from admin node for health checks"
}

resource "aws_security_group_rule" "CE_ConanHttpFromAlb" {
  security_group_id        = aws_security_group.CompilerExplorer.id
  type                     = "ingress"
  from_port                = 1080
  to_port                  = 1080
  source_security_group_id = aws_security_group.InternalServicesAlb.id
  protocol                 = "tcp"
  description              = "Allow HTTP access from the internal services ALB"
}

resource "aws_security_group_rule" "CE_HttpsFromAlb" {
  security_group_id        = aws_security_group.CompilerExplorer.id
  type                     = "ingress"
  from_port                = 443
  to_port                  = 443
  source_security_group_id = aws_security_group.CompilerExplorerAlb.id
  protocol                 = "tcp"
  description              = "Allow HTTPS access from the ALB"
}

resource "aws_security_group_rule" "CE_ConanHttpsFromAlb" {
  security_group_id        = aws_security_group.CompilerExplorer.id
  type                     = "ingress"
  from_port                = 1443
  to_port                  = 1443
  source_security_group_id = aws_security_group.InternalServicesAlb.id
  protocol                 = "tcp"
  description              = "Allow HTTPS access from the internal services ALB"
}

resource "aws_security_group" "CompilerExplorerAlb" {
  vpc_id      = module.ce_network.vpc.id
  name        = "ce-alb-sg"
  description = "Load balancer security group"
  tags = {
    Name = "CELoadBalancer"
  }
}

resource "aws_security_group" "InternalServicesAlb" {
  vpc_id      = module.ce_network.vpc.id
  name        = "internal-services-alb-sg"
  description = "Security group for internal services load balancer (conan, etc)"
  tags = {
    Name = "InternalServicesLoadBalancer"
  }
}

resource "aws_security_group_rule" "ALB_HttpsFromAnywhere" {
  security_group_id = aws_security_group.CompilerExplorerAlb.id
  type              = "ingress"
  from_port         = 443
  to_port           = 443
  cidr_blocks       = ["0.0.0.0/0"]
  ipv6_cidr_blocks  = ["::/0"]
  protocol          = "tcp"
  description       = "Allow HTTPS access from anywhere"
}

resource "aws_security_group_rule" "ALB_EgressToAnywhere" {
  security_group_id = aws_security_group.CompilerExplorerAlb.id
  type              = "egress"
  from_port         = 0
  to_port           = 65535
  cidr_blocks       = ["0.0.0.0/0"]
  ipv6_cidr_blocks  = ["::/0"]
  protocol          = "-1"
  description       = "Allow egress to anywhere"
}

# TODO: Consider restricting these ports to CloudFront IP ranges only for better security.
# Can use AWS managed prefix list: prefix_list_ids = ["pl-3b927c52"] instead of cidr_blocks.
# Ports 1080/1443 are only used by conan via CloudFront, so there's no legitimate direct access.
# Check with CE team before tightening to ensure no one is using direct ALB access for debugging.

resource "aws_security_group_rule" "InternalALB_ConanHttpsFromAnywhere" {
  security_group_id = aws_security_group.InternalServicesAlb.id
  type              = "ingress"
  from_port         = 1443
  to_port           = 1443
  cidr_blocks       = ["0.0.0.0/0"]
  ipv6_cidr_blocks  = ["::/0"]
  protocol          = "tcp"
  description       = "Allow HTTPS access from anywhere (port 1443 for conan)"
}

resource "aws_security_group_rule" "InternalALB_ConanHttpFromAnywhere" {
  security_group_id = aws_security_group.InternalServicesAlb.id
  type              = "ingress"
  from_port         = 1080
  to_port           = 1080
  cidr_blocks       = ["0.0.0.0/0"]
  ipv6_cidr_blocks  = ["::/0"]
  protocol          = "tcp"
  description       = "Allow HTTP access from anywhere (port 1080 for conan)"
}

resource "aws_security_group_rule" "InternalALB_EgressToAnywhere" {
  security_group_id = aws_security_group.InternalServicesAlb.id
  type              = "egress"
  from_port         = 0
  to_port           = 65535
  cidr_blocks       = ["0.0.0.0/0"]
  ipv6_cidr_blocks  = ["::/0"]
  protocol          = "-1"
  description       = "Allow egress to anywhere"
}

resource "aws_security_group_rule" "ALB_IngressFromCE" {
  security_group_id        = aws_security_group.CompilerExplorerAlb.id
  type                     = "ingress"
  from_port                = 0
  to_port                  = 65535
  source_security_group_id = aws_security_group.CompilerExplorer.id
  protocol                 = "tcp"
  description              = "Allow ingress from CE nodes"
}

resource "aws_security_group" "AdminNode" {
  vpc_id      = module.ce_network.vpc.id
  name        = "AdminNodeSecGroup"
  description = "Security for the admin node"
  tags = {
    Name = "AdminNode"
  }
}

# Packer's Linux build instances: reached over Session Manager, so no ingress.
resource "aws_security_group" "PackerBuild" {
  vpc_id      = module.ce_network.vpc.id
  name        = "PackerBuild"
  description = "Packer Linux image builds"
  tags = {
    Name = "PackerBuild"
  }
}

resource "aws_security_group_rule" "PackerBuild_EgressToAnywhere" {
  security_group_id = aws_security_group.PackerBuild.id
  type              = "egress"
  from_port         = 0
  to_port           = 65535
  cidr_blocks       = ["0.0.0.0/0"]
  ipv6_cidr_blocks  = ["::/0"]
  protocol          = "-1"
  description       = "Allow egress to anywhere"
}

# The packer build instance profile, made outside terraform.
resource "aws_iam_role_policy_attachment" "XaniaBlog_SsmManagedInstanceCore" {
  role       = "XaniaBlog"
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_security_group_rule" "Admin_Mosh" {
  security_group_id = aws_security_group.AdminNode.id
  type              = "ingress"
  from_port         = 60000
  to_port           = 61000
  cidr_blocks       = ["0.0.0.0/0"]
  ipv6_cidr_blocks  = ["::/0"]
  protocol          = "udp"
  description       = "Allow MOSH from anywhere"
}

resource "aws_security_group_rule" "Admin_SSH" {
  security_group_id = aws_security_group.AdminNode.id
  type              = "ingress"
  from_port         = 22
  to_port           = 22
  cidr_blocks       = ["0.0.0.0/0"]
  ipv6_cidr_blocks  = ["::/0"]
  protocol          = "tcp"
  description       = "Allow SSH from anywhere"
}

resource "aws_security_group_rule" "Admin_winRM" {
  # this is here as we (lazily) use the admin sec group for the packer builds.
  security_group_id = aws_security_group.AdminNode.id
  type              = "ingress"
  from_port         = 5986
  to_port           = 5986
  cidr_blocks       = ["0.0.0.0/0"]
  ipv6_cidr_blocks  = ["::/0"]
  protocol          = "tcp"
  description       = "Allow secure winrm from anywhere"
}

resource "aws_security_group_rule" "Admin_EgressToAnywhere" {
  security_group_id = aws_security_group.AdminNode.id
  type              = "egress"
  from_port         = 0
  to_port           = 65535
  cidr_blocks       = ["0.0.0.0/0"]
  ipv6_cidr_blocks  = ["::/0"]
  protocol          = "-1"
  description       = "Allow egress to anywhere"
}

resource "aws_security_group_rule" "Admin_IngressFromCE" {
  security_group_id        = aws_security_group.AdminNode.id
  type                     = "egress"
  from_port                = 0
  to_port                  = 65535
  source_security_group_id = aws_security_group.CompilerExplorer.id
  protocol                 = "tcp"
  description              = "Allow ingress from CE nodes"
}

data "aws_iam_policy_document" "InstanceAssumeRolePolicy" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      identifiers = ["ec2.amazonaws.com"]
      type        = "Service"
    }
  }
}

resource "aws_iam_role" "CompilerExplorerRole" {
  name               = "CompilerExplorerRole"
  description        = "Compiler Explorer node role"
  assume_role_policy = data.aws_iam_policy_document.InstanceAssumeRolePolicy.json
}

resource "aws_iam_role" "CompilerExplorerWindowsRole" {
  name               = "CompilerExplorerWindowsRole"
  description        = "Compiler Explorer Windows node role"
  assume_role_policy = data.aws_iam_policy_document.InstanceAssumeRolePolicy.json
}

# The conan and SMB servers used to share the compile nodes' role. They run no user code and need
# far less, and the compile nodes should not be able to read the conan server's secrets.
resource "aws_iam_role" "CeConanRole" {
  name               = "CeConanRole"
  description        = "Conan server role"
  assume_role_policy = data.aws_iam_policy_document.InstanceAssumeRolePolicy.json
}

resource "aws_iam_role" "CeSmbServerRole" {
  name               = "CeSmbServerRole"
  description        = "SMB server role"
  assume_role_policy = data.aws_iam_policy_document.InstanceAssumeRolePolicy.json
}

resource "aws_iam_role" "CeRouterRole" {
  name               = "CeRouterRole"
  description        = "CE Router instances role"
  assume_role_policy = data.aws_iam_policy_document.InstanceAssumeRolePolicy.json
}

data "aws_iam_policy" "CloudWatchAgentServerPolicy" {
  arn = "arn:aws:iam::052730242331:policy/CloudWatchAgentServerPolicy"
}

data "aws_iam_policy_document" "CeModifyStoredState" {
  statement {
    sid = "DatabaseAccessSid"
    actions = [
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
      "dynamodb:DescribeTable",
      "dynamodb:GetItem",
      "dynamodb:Scan",
      "dynamodb:Query"
    ]
    resources = [aws_dynamodb_table.links.arn]
  }
  statement {
    sid     = "S3AccessSid"
    actions = ["s3:*"]
    resources = [
      "${aws_s3_bucket.storage-godbolt-org.arn}/*",
      aws_s3_bucket.storage-godbolt-org.arn
    ]
  }
}

resource "aws_iam_policy" "ScanLibraryBuildHistory" {
  name        = "ScanLibraryBuildHistory"
  description = "Can scan/query library build history"
  policy      = data.aws_iam_policy_document.ScanLibraryBuildHistory.json
}

data "aws_iam_policy_document" "ScanLibraryBuildHistory" {
  statement {
    sid = "ScanLibraryBuildHistory"
    actions = [
      "dynamodb:Scan",
      "dynamodb:Query"
    ]
    resources = [
      aws_dynamodb_table.library-build-history.arn,
      "${aws_dynamodb_table.library-build-history.arn}/index/*",
    ]
  }
}

resource "aws_iam_policy" "UpdateLibraryBuildHistory" {
  name        = "UpdateLibraryBuildHistory"
  description = "Can update library build history"
  policy      = data.aws_iam_policy_document.UpdateLibraryBuildHistory.json
}

data "aws_iam_policy_document" "UpdateLibraryBuildHistory" {
  statement {
    sid = "UpdateLibraryBuildHistory"
    actions = [
      "dynamodb:PutItem",
      "dynamodb:UpdateItem"
    ]
    resources = [aws_dynamodb_table.library-build-history.arn]
  }
}

resource "aws_iam_policy" "CeModifyStoredState" {
  name        = "CeModifyStoredState"
  description = "Can create and list short links for compiler explorer"
  policy      = data.aws_iam_policy_document.CeModifyStoredState.json
}

data "aws_iam_policy_document" "ReadGooGlLinks" {
  statement {
    sid = "ReadGooGlLinks"
    actions = [
      "dynamodb:GetItem"
    ]
    resources = [aws_dynamodb_table.goo_gl_links.arn]
  }
}

resource "aws_iam_policy" "ReadGooGlLinks" {
  name        = "ReadGooGlLinks"
  description = "Read-only access to goo.gl links table"
  policy      = data.aws_iam_policy_document.ReadGooGlLinks.json
}

data "aws_iam_policy_document" "CePutCompileStatsLog" {
  statement {
    sid     = "CePutCompileStatsLog"
    actions = ["s3:PutObject"]
    resources = [
      "${aws_s3_bucket.compiler-explorer-logs.arn}/compile-stats/*"
    ]
  }
}

resource "aws_iam_policy" "CePutCompileStatsLog" {
  name        = "CePutCompileStatsLog"
  description = "Can write to compile-stats log bucket"
  policy      = data.aws_iam_policy_document.CePutCompileStatsLog.json
}

data "aws_iam_policy_document" "CeSqsPushPop" {
  statement {
    sid = "CeSqsPushPop"
    actions = [
      "sqs:SendMessage",
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:ChangeMessageVisibility"
    ]
    resources = [
      aws_sqs_queue.prod-execqueue-aarch64-linux-cpu.arn,
      aws_sqs_queue.staging-execqueue-aarch64-linux-cpu.arn,
    ]
  }
  # CE reads the depth of every execution queue, to tell a user how many runs are ahead of theirs and to turn
  # benchmarks away while the profile queue is full (benchmarkMaxQueued). It only reveals counts, so it covers every
  # queue named like one, and a new execution queue needs nothing here.
  statement {
    sid       = "CeSqsExecQueueDepth"
    actions   = ["sqs:GetQueueAttributes"]
    resources = ["arn:aws:sqs:us-east-1:${data.aws_caller_identity.current.account_id}:*-execqueue-*"]
  }
  # CE hosts only hand benchmarks to the profile hosts; only those hosts take them off the queue.
  statement {
    sid     = "CeSqsPushProfile"
    actions = ["sqs:SendMessage"]
    resources = [
      aws_sqs_queue.prod-execqueue-amd64-linux-profile.arn,
      aws_sqs_queue.staging-execqueue-amd64-linux-profile.arn,
    ]
  }
  statement {
    sid = "CompilationQueueAccess"
    actions = [
      "sqs:SendMessage",
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:ChangeMessageVisibility",
      "sqs:GetQueueAttributes"
    ]
    resources = [
      module.beta_blue_green.sqs_queue_blue_arn,
      module.beta_blue_green.sqs_queue_green_arn,
      module.staging_blue_green.sqs_queue_blue_arn,
      module.staging_blue_green.sqs_queue_green_arn,
      module.prod_blue_green.sqs_queue_blue_arn,
      module.prod_blue_green.sqs_queue_green_arn,
      module.gpu_blue_green.sqs_queue_blue_arn,
      module.gpu_blue_green.sqs_queue_green_arn,
    ]
  }
}

resource "aws_iam_policy" "CeSqsPushPop" {
  name        = "CeSqsPushPop"
  description = "Can push/pop SQS execution queues and receive compilation queue messages"
  policy      = data.aws_iam_policy_document.CeSqsPushPop.json
}

# IAM policy for CE Router to access CompilerRouting DynamoDB table
data "aws_iam_policy_document" "CeRouterDynamoDB" {
  statement {
    sid = "CompilerRoutingAccess"
    actions = [
      "dynamodb:GetItem",
      "dynamodb:Query",
      "dynamodb:Scan"
    ]
    resources = [
      aws_dynamodb_table.compiler_routing.arn
    ]
  }

  statement {
    sid = "WebSocketConnectionsAccess"
    actions = [
      "dynamodb:GetItem",
      "dynamodb:PutItem",
      "dynamodb:DeleteItem",
      "dynamodb:Query",
      "dynamodb:Scan"
    ]
    resources = [
      aws_dynamodb_table.events-connections.arn,
      "${aws_dynamodb_table.events-connections.arn}/index/SubscriptionIndex"
    ]
  }
}

resource "aws_iam_policy" "CeRouterDynamoDB" {
  name        = "CeRouterDynamoDB"
  description = "CE Router access to DynamoDB tables for routing and WebSocket connections"
  policy      = data.aws_iam_policy_document.CeRouterDynamoDB.json
}

# IAM policy for CE Router to access API Gateway WebSocket API
data "aws_iam_policy_document" "CeRouterApiGateway" {
  statement {
    sid = "WebSocketApiAccess"
    actions = [
      "execute-api:ManageConnections",
      "execute-api:Invoke"
    ]
    resources = ["arn:aws:execute-api:*:*:*/prod/POST/@connections/*"]
  }
}

resource "aws_iam_policy" "CeRouterApiGateway" {
  name        = "CeRouterApiGateway"
  description = "CE Router access to API Gateway WebSocket API"
  policy      = data.aws_iam_policy_document.CeRouterApiGateway.json
}

# IAM policy for CE Router read-only S3 access
data "aws_iam_policy_document" "CeRouterS3ReadOnly" {
  statement {
    sid = "S3ReadOnlyAccess"
    actions = [
      "s3:GetObject",
      "s3:ListBucket"
    ]
    resources = [
      "${aws_s3_bucket.storage-godbolt-org.arn}/*",
      aws_s3_bucket.storage-godbolt-org.arn
    ]
  }
}

resource "aws_iam_policy" "CeRouterS3ReadOnly" {
  name        = "CeRouterS3ReadOnly"
  description = "CE Router read-only access to storage S3 bucket"
  policy      = data.aws_iam_policy_document.CeRouterS3ReadOnly.json
}

# IAM policy for CE Router SQS send-only access
data "aws_iam_policy_document" "CeRouterSQSSendOnly" {
  statement {
    sid = "SQSSendMessages"
    actions = [
      "sqs:SendMessage",
      "sqs:GetQueueAttributes"
    ]
    resources = ["arn:aws:sqs:us-east-1:*:*-compilation-queue-*.fifo"]
  }
}

resource "aws_iam_policy" "CeRouterSQSSendOnly" {
  name        = "CeRouterSQSSendOnly"
  description = "CE Router send-only access to compilation queues"
  policy      = data.aws_iam_policy_document.CeRouterSQSSendOnly.json
}

data "aws_iam_policy_document" "AccessCeParams" {
  statement {
    actions = [
      "ssm:Describe*",
      "ssm:Get*",
      "ssm:List*"
    ]
    // These secrets are externally managed. There's no way I can find to refer to them using data stanzas without
    // storing their contents here too.
    resources = ["arn:aws:ssm:us-east-1:052730242331:parameter/compiler-explorer/*"]
  }
}

resource "aws_iam_policy" "AccessCeParams" {
  name        = "AccessCeParams"
  description = "Can read Compiler Explorer parameters/secrets"
  policy      = data.aws_iam_policy_document.AccessCeParams.json
}

// Attached to the ce-ci library builder runner roles (compiler-explorer/ce-ci data-infra-policies.tf)
data "aws_iam_policy_document" "CeCiRunnerParameterAccess" {
  statement {
    sid     = "OnlyRunnerParameters"
    effect  = "Deny"
    actions = ["ssm:GetParameter*"]
    not_resources = [
      "arn:aws:ssm:us-east-1:052730242331:parameter/github-action-runners/ce-ci/*/runners/*",
      "arn:aws:ssm:us-east-1:052730242331:parameter/compiler-explorer/conanpwd",
      "arn:aws:ssm:us-east-1:052730242331:parameter/compiler-explorer/smbserverProd",
    ]
  }
  statement {
    sid       = "NoSecrets"
    effect    = "Deny"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = ["*"]
  }
}

resource "aws_iam_policy" "CeCiRunnerParameterAccess" {
  name        = "CeCiRunnerParameterAccess"
  description = "Limits CI runners to the parameters they use"
  policy      = data.aws_iam_policy_document.CeCiRunnerParameterAccess.json
}

// Attached to the ce-ci runner types that only build compilers: those jobs get what they need from
// GitHub, so the role reads nothing beyond the runner's own start-up parameters. The library
// builders use CeCiRunnerParameterAccess above (conan password, SMB address).
data "aws_iam_policy_document" "CeCiRunnerOwnParametersOnly" {
  statement {
    sid     = "OnlyRunnerParameters"
    effect  = "Deny"
    actions = ["ssm:GetParameter*"]
    not_resources = [
      "arn:aws:ssm:us-east-1:052730242331:parameter/github-action-runners/ce-ci/*/runners/*",
    ]
  }
  statement {
    sid       = "NoSecrets"
    effect    = "Deny"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = ["*"]
  }
}

resource "aws_iam_policy" "CeCiRunnerOwnParametersOnly" {
  name        = "CeCiRunnerOwnParametersOnly"
  description = "Limits non-builder CI runners to their own start-up parameters"
  policy      = data.aws_iam_policy_document.CeCiRunnerOwnParametersOnly.json
}

# Machines that run user code, or sit next to ones that do, get only the parameters they read.
# AmazonSSMManagedInstanceCore (for Run Command) and CloudWatchAgentServerPolicy both allow
# ssm:GetParameter on "*", and AccessCeParams allows all of /compiler-explorer/*; without an
# explicit deny, anything that gets hold of a node's credentials can read every secret we store.
# Each list is what that role's start-up scripts and server actually fetch.
locals {
  ce_parameter_prefix = "arn:aws:ssm:us-east-1:052730242331:parameter/compiler-explorer"
  node_parameters = {
    # Linux nodes (init/start.sh, lib/aws.ts in compiler-explorer)
    CompilerExplorerRole = [
      "${local.ce_parameter_prefix}/logDestHost",
      "${local.ce_parameter_prefix}/logDestPort",
      "${local.ce_parameter_prefix}/sentryDsn",
    ]
    # init/start.ps1, init/start-builder.ps1, init/do-discovery.ps1
    CompilerExplorerWindowsRole = [
      "${local.ce_parameter_prefix}/logDestHost",
      "${local.ce_parameter_prefix}/logDestPort",
      "${local.ce_parameter_prefix}/sentryDsn",
      "${local.ce_parameter_prefix}/promPassword",
      "${local.ce_parameter_prefix}/smbserverProd",
      "${local.ce_parameter_prefix}/smbserverStaging",
      "${local.ce_parameter_prefix}/smbserverTest",
    ]
    # init/start-conan.sh
    CeConanRole = [
      "${local.ce_parameter_prefix}/conanproxysecret",
      "${local.ce_parameter_prefix}/conanpwd",
    ]
    # init/start-router.sh, and ce-router's active colour lookup per environment
    CeRouterRole = [
      "${local.ce_parameter_prefix}/logDestHostRouter",
      "${local.ce_parameter_prefix}/logDestPortRouter",
      "${local.ce_parameter_prefix}/*/active-color",
    ]
  }
}

data "aws_iam_policy_document" "NodeParameterAccess" {
  for_each = local.node_parameters
  statement {
    sid           = "NoOtherParameters"
    effect        = "Deny"
    actions       = ["ssm:GetParameter*", "ssm:DescribeParameters"]
    not_resources = each.value
  }
  statement {
    sid       = "NoSecrets"
    effect    = "Deny"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = ["*"]
  }
}

resource "aws_iam_policy" "NodeParameterAccess" {
  for_each    = local.node_parameters
  name        = "${each.key}ParameterAccess"
  description = "Limits ${each.key} to the parameters it reads"
  policy      = data.aws_iam_policy_document.NodeParameterAccess[each.key].json
}

resource "aws_iam_role_policy_attachment" "NodeParameterAccess" {
  for_each   = local.node_parameters
  role       = each.key
  policy_arn = aws_iam_policy.NodeParameterAccess[each.key].arn
  # The roles are named by key, not by reference, so say that they must exist first.
  depends_on = [
    aws_iam_role.CompilerExplorerRole,
    aws_iam_role.CompilerExplorerWindowsRole,
    aws_iam_role.CeRouterRole,
    aws_iam_role.CeConanRole,
  ]
}

data "aws_iam_policy_document" "ReadS3Minimal" {
  statement {
    actions = ["s3:Get*"]
    resources = [
      "${aws_s3_bucket.compiler-explorer.arn}/authorized_keys/*",
      "${aws_s3_bucket.compiler-explorer.arn}/version/*"
    ]
  }
}

resource "aws_iam_policy" "ReadS3Minimal" {
  name        = "ReadS3Minimal"
  description = "Minimum possible read access to S3 to boot an instance"
  policy      = data.aws_iam_policy_document.ReadS3Minimal.json
}

resource "aws_iam_instance_profile" "CompilerExplorerRole" {
  name = "CompilerExplorerRole"
  role = aws_iam_role.CompilerExplorerRole.name
}

resource "aws_iam_instance_profile" "CompilerExplorerWindowsRole" {
  name = "CompilerExplorerWindowsRole"
  role = aws_iam_role.CompilerExplorerWindowsRole.name
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerRole_attach_CloudWatchAgentServerPolicy" {
  role       = aws_iam_role.CompilerExplorerRole.name
  policy_arn = data.aws_iam_policy.CloudWatchAgentServerPolicy.arn
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerRole_attach_CeModifyStoredState" {
  role       = aws_iam_role.CompilerExplorerRole.name
  policy_arn = aws_iam_policy.CeModifyStoredState.arn
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerRole_attach_AccessCeParams" {
  role       = aws_iam_role.CompilerExplorerRole.name
  policy_arn = aws_iam_policy.AccessCeParams.arn
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerRole_attach_ReadS3Minimal" {
  role       = aws_iam_role.CompilerExplorerRole.name
  policy_arn = aws_iam_policy.ReadS3Minimal.arn
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerRole_attach_WriteCompileStatsLogs" {
  role       = aws_iam_role.CompilerExplorerRole.name
  policy_arn = aws_iam_policy.CePutCompileStatsLog.arn
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerRole_attach_CeSqsPushPop" {
  role       = aws_iam_role.CompilerExplorerRole.name
  policy_arn = aws_iam_policy.CeSqsPushPop.arn
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerRole_attach_ReadGooGlLinks" {
  role       = aws_iam_role.CompilerExplorerRole.name
  policy_arn = aws_iam_policy.ReadGooGlLinks.arn
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerRole_attach_AmazonSSMManagedInstanceCore" {
  role       = aws_iam_role.CompilerExplorerRole.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

// Conan server: its two secrets (start-up), the library build history it serves (conanproxy), and
// Session Manager. The SMB server only needs Session Manager.
resource "aws_iam_instance_profile" "CeConanRole" {
  name = "CeConanRole"
  role = aws_iam_role.CeConanRole.name
}

resource "aws_iam_role_policy_attachment" "CeConanRole_attach_AccessCeParams" {
  role       = aws_iam_role.CeConanRole.name
  policy_arn = aws_iam_policy.AccessCeParams.arn
}

resource "aws_iam_role_policy_attachment" "CeConanRole_attach_ScanLibraryBuildHistory" {
  role       = aws_iam_role.CeConanRole.name
  policy_arn = aws_iam_policy.ScanLibraryBuildHistory.arn
}

resource "aws_iam_role_policy_attachment" "CeConanRole_attach_AmazonSSMManagedInstanceCore" {
  role       = aws_iam_role.CeConanRole.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "CeSmbServerRole" {
  name = "CeSmbServerRole"
  role = aws_iam_role.CeSmbServerRole.name
}

resource "aws_iam_role_policy_attachment" "CeSmbServerRole_attach_AmazonSSMManagedInstanceCore" {
  role       = aws_iam_role.CeSmbServerRole.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

# AmazonSSMManagedInstanceCore allows ssm:GetParameter on "*". The SMB server reads no parameters,
# so deny them all (the other roles get a per-role allow-list from NodeParameterAccess instead).
resource "aws_iam_role_policy" "CeSmbServerRole_NoParameters" {
  name = "NoParametersOrSecrets"
  role = aws_iam_role.CeSmbServerRole.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "NoParametersOrSecrets"
        Effect   = "Deny"
        Action   = ["ssm:GetParameter*", "ssm:DescribeParameters", "secretsmanager:GetSecretValue"]
        Resource = "*"
      },
    ]
  })
}

// CE Router Role policy attachments
resource "aws_iam_role_policy_attachment" "CeRouterRole_attach_CeRouterDynamoDB" {
  role       = aws_iam_role.CeRouterRole.name
  policy_arn = aws_iam_policy.CeRouterDynamoDB.arn
}


resource "aws_iam_role_policy_attachment" "CeRouterRole_attach_CeRouterS3ReadOnly" {
  role       = aws_iam_role.CeRouterRole.name
  policy_arn = aws_iam_policy.CeRouterS3ReadOnly.arn
}

resource "aws_iam_role_policy_attachment" "CeRouterRole_attach_CeRouterSQSSendOnly" {
  role       = aws_iam_role.CeRouterRole.name
  policy_arn = aws_iam_policy.CeRouterSQSSendOnly.arn
}

resource "aws_iam_role_policy_attachment" "CeRouterRole_attach_AmazonSSMManagedInstanceCore" {
  role       = aws_iam_role.CeRouterRole.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

// CompilerExplorerRole but for Windows machines
data "aws_iam_policy_document" "CeWindowsCompilationQueues" {
  statement {
    actions = [
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:ChangeMessageVisibility",
      "sqs:GetQueueAttributes"
    ]
    resources = [
      module.winprod_blue_green.sqs_queue_blue_arn,
      module.winprod_blue_green.sqs_queue_green_arn,
      module.winstaging_blue_green.sqs_queue_blue_arn,
      module.winstaging_blue_green.sqs_queue_green_arn,
      module.wintest_blue_green.sqs_queue_blue_arn,
      module.wintest_blue_green.sqs_queue_green_arn,
    ]
  }
}

resource "aws_iam_policy" "CeWindowsCompilationQueues" {
  name        = "CeWindowsCompilationQueues"
  description = "Windows compile nodes take compilations from their environments' compilation queues"
  policy      = data.aws_iam_policy_document.CeWindowsCompilationQueues.json
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerWindowsRole_attach_CeWindowsCompilationQueues" {
  role       = aws_iam_role.CompilerExplorerWindowsRole.name
  policy_arn = aws_iam_policy.CeWindowsCompilationQueues.arn
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerWindowsRole_attach_CloudWatchAgentServerPolicy" {
  role       = aws_iam_role.CompilerExplorerWindowsRole.name
  policy_arn = data.aws_iam_policy.CloudWatchAgentServerPolicy.arn
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerWindowsRole_attach_CeModifyStoredState" {
  role       = aws_iam_role.CompilerExplorerWindowsRole.name
  policy_arn = aws_iam_policy.CeModifyStoredState.arn
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerWindowsRole_attach_WriteCompileStatsLogs" {
  role       = aws_iam_role.CompilerExplorerWindowsRole.name
  policy_arn = aws_iam_policy.CePutCompileStatsLog.arn
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerWindowsRole_attach_AccessCeParams" {
  role       = aws_iam_role.CompilerExplorerWindowsRole.name
  policy_arn = aws_iam_policy.AccessCeParams.arn
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerWindowsRole_attach_ReadS3Minimal" {
  role       = aws_iam_role.CompilerExplorerWindowsRole.name
  policy_arn = aws_iam_policy.ReadS3Minimal.arn
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerWindowsRole_attach_AmazonSSMManagedInstanceCore" {
  role       = aws_iam_role.CompilerExplorerWindowsRole.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerWindowsRole_attach_ReadGooGlLinks" {
  role       = aws_iam_role.CompilerExplorerWindowsRole.name
  policy_arn = aws_iam_policy.ReadGooGlLinks.arn
}

// This is for the auth node temporarily to allow port 3000 from the alb
resource "aws_security_group_rule" "CE_AuthHttpFromAlb" {
  security_group_id        = aws_security_group.AdminNode.id
  type                     = "ingress"
  from_port                = 3000
  to_port                  = 3000
  source_security_group_id = aws_security_group.CompilerExplorerAlb.id
  protocol                 = "tcp"
  description              = "Allow port 3000 access from the ALB"
}








data "aws_iam_policy_document" "CeBuilderStorageAccess" {
  statement {
    sid     = "S3Access"
    actions = ["s3:*"]
    resources = [
      "${aws_s3_bucket.compiler-explorer.arn}/opt/*",
      "${aws_s3_bucket.compiler-explorer.arn}/opt-nonfree/*",
      "${aws_s3_bucket.compiler-explorer.arn}/dist/*",
      "${aws_s3_bucket.ce-cdn-net.arn}/*",
    ]
  }
  statement {
    sid = "BuildTableAccess"
    actions = [
      "dynamodb:PutItem",
      "dynamodb:UpdateItem",
      "dynamodb:DescribeTable",
      "dynamodb:GetItem",
      "dynamodb:Scan",
      "dynamodb:Query"
    ]
    resources = [aws_dynamodb_table.compiler-builds.arn]
  }
}

resource "aws_iam_policy" "CeBuilderStorageAccess" {
  name        = "CeBuilderStorageAccess"
  description = "Can write to S3 (in the appropriate locations only) and build table "
  policy      = data.aws_iam_policy_document.CeBuilderStorageAccess.json
}






resource "aws_security_group" "efs" {
  vpc_id      = module.ce_network.vpc.id
  name        = "EFS"
  description = "EFS access for Compiler Explorer"
  tags = {
    Name = "EFS"
  }
}

resource "aws_security_group_rule" "efs_outbound" {
  lifecycle {
    create_before_destroy = true
  }
  security_group_id = aws_security_group.efs.id
  type              = "egress"
  from_port         = 0
  to_port           = 65535
  cidr_blocks       = ["0.0.0.0/0"]
  ipv6_cidr_blocks  = ["::/0"]
  protocol          = "all"
}

resource "aws_security_group_rule" "efs_inbound" {
  for_each = {
    "Admin"              = aws_security_group.AdminNode.id,
    "PackerBuild"        = aws_security_group.PackerBuild.id,
    "Compilation"        = aws_security_group.CompilerExplorer.id
    "CI-x64"             = data.aws_security_group.linux_x64.id
    "CI-arm64"           = data.aws_security_group.linux_arm64.id
    "CI-lin-builder-x64" = data.aws_security_group.linux_x64_builder.id
    "CI-x64-small"       = data.aws_security_group.linux_x64_small.id
    "CI-x64-medium"      = data.aws_security_group.linux_x64_medium.id
  }
  security_group_id        = aws_security_group.efs.id
  type                     = "ingress"
  from_port                = 0
  to_port                  = 65535
  protocol                 = "all"
  source_security_group_id = each.value
  description              = "${each.key} node acccess"
}

resource "aws_iam_user" "github" {
  name = "github"
}

resource "aws_iam_user_policy_attachment" "github_attach_CeBuilderStorageAccess" {
  user       = aws_iam_user.github.name
  policy_arn = aws_iam_policy.CeBuilderStorageAccess.arn
}

resource "aws_iam_role" "CompilerExplorerAdminNode" {
  name               = "CompilerExplorerAdminNode"
  description        = "Compiler Explorer admin node role"
  assume_role_policy = data.aws_iam_policy_document.InstanceAssumeRolePolicy.json
}

resource "aws_iam_instance_profile" "CompilerExplorerAdminNode" {
  name = "CompilerExplorerAdminNode"
  role = aws_iam_role.CompilerExplorerAdminNode.name
}

resource "aws_iam_instance_profile" "CeRouterRole" {
  name = "CeRouterRole"
  role = aws_iam_role.CeRouterRole.name
}

data "aws_iam_policy" "CloudWatchAgentAdminPolicy" {
  arn = "arn:aws:iam::052730242331:policy/CloudWatchAgentAdminPolicy"
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerAdminNode_attach_CloudWatchAgentServerPolicy" {
  role       = aws_iam_role.CompilerExplorerAdminNode.name
  policy_arn = data.aws_iam_policy.CloudWatchAgentAdminPolicy.arn
}

resource "aws_iam_role_policy_attachment" "CompilerExplorerAdminNode_attach_managed" {
  for_each = {
    "AmazonEC2FullAccess" : true,
    "AmazonS3FullAccess" : true,
    "CloudWatchFullAccess" : true,
    "AmazonDynamoDBFullAccess" : true,
    "service-role/AWSQuicksightAthenaAccess" : true,
    "CloudFrontFullAccess" : true,
  }
  role       = aws_iam_role.CompilerExplorerAdminNode.name
  policy_arn = "arn:aws:iam::aws:policy/${each.key}"
}

/* API Gateway Logging */

data "aws_iam_policy_document" "api_gw_trust_policy" {
  statement {
    actions = ["sts:AssumeRole"]
    effect  = "Allow"
    principals {
      type        = "Service"
      identifiers = ["apigateway.amazonaws.com", "lambda.amazonaws.com"]
    }
  }
}

/* note: this role is manually attached to API Gateway under Settings -> Logging -> CloudWatch log role ARN, it cannot be set via TF */
resource "aws_iam_role" "iam_for_apigw" {
  name               = "iam_for_apigw"
  assume_role_policy = data.aws_iam_policy_document.api_gw_trust_policy.json
}

resource "aws_iam_role_policy_attachment" "api_gw_logging_policy" {
  role       = aws_iam_role.iam_for_apigw.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonAPIGatewayPushToCloudWatchLogs"
}


# Look up CI runner security groups created by ce-ci terraform
data "aws_security_group" "windows_builder" {
  filter {
    name   = "tag:ghr:environment"
    values = ["ce-ci-windows-x64-win-builder"]
  }
}

data "aws_security_group" "linux_x64" {
  filter {
    name   = "tag:ghr:environment"
    values = ["ce-ci-linux-x64"]
  }
}

data "aws_security_group" "linux_arm64" {
  filter {
    name   = "tag:ghr:environment"
    values = ["ce-ci-linux-arm64"]
  }
}

data "aws_security_group" "linux_x64_builder" {
  filter {
    name   = "tag:ghr:environment"
    values = ["ce-ci-linux-x64-builder"]
  }
}

data "aws_security_group" "linux_x64_small" {
  filter {
    name   = "tag:ghr:environment"
    values = ["ce-ci-linux-x64-small"]
  }
}

data "aws_security_group" "linux_x64_medium" {
  filter {
    name   = "tag:ghr:environment"
    values = ["ce-ci-linux-x64-medium"]
  }
}

resource "aws_security_group_rule" "WinBuilder_SmbLocally" {
  security_group_id        = aws_security_group.CompilerExplorer.id
  type                     = "ingress"
  from_port                = 445
  to_port                  = 445
  source_security_group_id = data.aws_security_group.windows_builder.id
  protocol                 = "tcp"
  description              = "Allow SMB access from Windows builder"
}

# Read-only IAM user for Molty (AI assistant) to monitor and debug CE infrastructure and AWS usage.
# Access key is managed outside Terraform.
# force_destroy allows terraform destroy to succeed even if an access key exists.
resource "aws_iam_user" "molty" {
  name          = "molty"
  force_destroy = true
  tags = {
    Description = "Read-only monitoring user for Molty AI assistant"
  }
}

locals {
  molty_readonly_policy_arns = toset([
    "arn:aws:iam::aws:policy/AWSBillingReadOnlyAccess",
    "arn:aws:iam::aws:policy/ReadOnlyAccess",
  ])
}

resource "aws_iam_user_policy_attachment" "molty_readonly" {
  for_each = local.molty_readonly_policy_arns

  user       = aws_iam_user.molty.name
  policy_arn = each.value
}

resource "aws_iam_user_policy" "molty_readonly_extras" {
  name = "molty-readonly-extras"
  user = aws_iam_user.molty.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "NoSecrets"
        Effect   = "Deny"
        Action   = ["ssm:GetParameter*", "secretsmanager:GetSecretValue"]
        Resource = "*"
      },
      {
        Sid    = "AthenaQueries"
        Effect = "Allow"
        Action = [
          "athena:StartQueryExecution",
          "athena:StopQueryExecution",
          "athena:GetQueryExecution",
          "athena:GetQueryResults",
        ]
        Resource = aws_athena_workgroup.molty.arn
      },
      {
        Sid      = "AthenaResultsOutput"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:AbortMultipartUpload"]
        Resource = "${aws_s3_bucket.compiler-explorer-logs.arn}/athena-results/molty/*"
      },
    ]
  })
}
