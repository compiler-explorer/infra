# A persistent c8i.xlarge for trying perf, nsjail and CPU-stability settings interactively, ahead of
# the "profile" execution environment (dedicated benchmark hosts, compiler-explorer#9731). Like the
# runners, it can sit stopped between uses.
#
# AI agents (agents.tf) may run shell commands on it as root (see agents_profile_test below), so it is kept
# outside CE's trust zone: a stock Ubuntu image rather than the node AMI (which has credentials
# baked in), its own security group with no route to EFS, and a role that only lets the SSM agent
# register. Toolchains, nsjail and perf are installed on the box from public sources.

data "aws_ami" "ubuntu_noble_amd64" {
  most_recent = true
  owners      = ["099720109477"] # Canonical
  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"]
  }
}

resource "aws_security_group" "ProfileTest" {
  vpc_id      = module.ce_network.vpc.id
  name        = "profile-test-sg"
  description = "Profile test instance: no inbound, outbound only"
  tags = {
    Name = "ProfileTest"
  }
}

resource "aws_security_group_rule" "ProfileTest_EgressToAll" {
  security_group_id = aws_security_group.ProfileTest.id
  type              = "egress"
  from_port         = 0
  to_port           = 65535
  cidr_blocks       = ["0.0.0.0/0"]
  ipv6_cidr_blocks  = ["::/0"]
  protocol          = "-1"
  description       = "Package installs, GitHub and the SSM agent"
}

resource "aws_iam_role" "CeProfileTestRole" {
  name               = "CeProfileTestRole"
  description        = "Profile test instance: SSM agent registration only"
  assume_role_policy = data.aws_iam_policy_document.InstanceAssumeRolePolicy.json
}

resource "aws_iam_role_policy_attachment" "CeProfileTestRole_SsmCore" {
  role       = aws_iam_role.CeProfileTestRole.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

# AmazonSSMManagedInstanceCore allows ssm:GetParameter on "*", which would hand root on the box
# every CE parameter, secrets included. The agent does not need it for Run Command.
resource "aws_iam_role_policy" "CeProfileTestRole_NoParameters" {
  name = "NoParametersOrSecrets"
  role = aws_iam_role.CeProfileTestRole.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "NoParametersOrSecrets"
        Effect   = "Deny"
        Action   = ["ssm:GetParameter*", "secretsmanager:GetSecretValue"]
        Resource = "*"
      },
    ]
  })
}

resource "aws_iam_instance_profile" "CeProfileTestRole" {
  name = "CeProfileTestRole"
  role = aws_iam_role.CeProfileTestRole.name
}

resource "aws_instance" "CEProfileTest" {
  ami                         = data.aws_ami.ubuntu_noble_amd64.id
  iam_instance_profile        = aws_iam_instance_profile.CeProfileTestRole.name
  instance_type               = "c8i.xlarge"
  monitoring                  = false
  key_name                    = "mattgodbolt"
  subnet_id                   = local.admin_subnet
  vpc_security_group_ids      = [aws_security_group.ProfileTest.id]
  associate_public_ip_address = true

  # One thread per core: a benchmark pinned to one core cannot then share it with the other
  # hyperthread, which cost 40-65% on some benchmarks when that thread was busy. Same price.
  cpu_options {
    core_count       = 2
    threads_per_core = 1
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = 32
    delete_on_termination = true
  }

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }

  lifecycle {
    # A newer Ubuntu image should not replace the box (and whatever is set up on it) on the next
    # apply. As for CERunner, a stopped instance must not be replaced for losing its public IP.
    ignore_changes = [ami, associate_public_ip_address]
  }

  tags = {
    Name = "CEProfileTest"
  }
}

# Lets AI agents run shell commands as root on this instance. Their only other one is the admin node
# (admin_run.tf). Scoped by ARN rather than by tag, so tagging another instance cannot extend it. Reading command output is
# already covered by ReadOnlyAccess. CancelCommand has no resource-level scoping.
resource "aws_iam_group_policy" "agents_profile_test" {
  name  = "agents-profile-test"
  group = aws_iam_group.agents.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "RunShellOnProfileTestOnly"
        Effect = "Allow"
        Action = "ssm:SendCommand"
        Resource = [
          aws_instance.CEProfileTest.arn,
          "arn:aws:ssm:us-east-1::document/AWS-RunShellScript",
        ]
      },
      {
        Sid      = "CancelCommands"
        Effect   = "Allow"
        Action   = "ssm:CancelCommand"
        Resource = "*"
      },
    ]
  })
}
