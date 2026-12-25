packer {
  required_plugins {
    amazon = {
      source  = "github.com/hashicorp/amazon"
      version = "~> 1"
    }
  }
}

variable "BRANCH" {
  type    = string
  default = "main"
}

variable "MY_ACCESS_KEY" {
  type    = string
  default = ""
}

variable "MY_SECRET_KEY" {
  type    = string
  default = ""
}

variable "RELEASE" {
  type        = string
  description = "Path of the ce-clangd release tarball; its SHA-256 must match clangd-release.sha256"
}

data "amazon-ami" "noble" {
  access_key = "${var.MY_ACCESS_KEY}"
  filters = {
    name                = "ubuntu/images/*ubuntu-noble-24.04-amd64-server-*"
    root-device-type    = "ebs"
    virtualization-type = "hvm"
  }
  most_recent = true
  owners      = ["099720109477"]
  region      = "us-east-1"
  secret_key  = "${var.MY_SECRET_KEY}"
}

locals { timestamp = regex_replace(timestamp(), "[- TZ:]", "") }

source "amazon-ebs" "noble" {
  access_key                  = "${var.MY_ACCESS_KEY}"
  ami_name                    = "compiler-explorer clangd 24.04 @ ${local.timestamp}"
  associate_public_ip_address = true
  iam_instance_profile        = "XaniaBlog"
  instance_type               = "m7a.large"
  launch_block_device_mappings {
    delete_on_termination = true
    device_name           = "/dev/sda1"
    volume_size           = 20
    volume_type           = "gp3"
    encrypted             = true
  }
  region = "us-east-1"
  run_volume_tags = {
    Site = "CompilerExplorer"
  }
  secret_key = "${var.MY_SECRET_KEY}"
  security_group_filter {
    filters = {
      "group-name" = "PackerBuild"
    }
  }
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  imds_support  = "v2.0"
  source_ami    = "${data.amazon-ami.noble.id}"
  ssh_interface = "session_manager"
  ssh_username  = "ubuntu"
  subnet_id     = "subnet-1df1e135"
  tags = {
    Site       = "CompilerExplorer"
    AmiCleanup = "auto"
  }
  vpc_id = "vpc-17209172"
}

build {
  sources = ["source.amazon-ebs.noble"]

  provisioner "file" {
    destination = "/home/ubuntu/"
    source      = "packer"
  }

  provisioner "file" {
    destination = "/tmp/ce-clangd.tar.gz"
    source      = var.RELEASE
  }

  provisioner "shell" {
    execute_command = "{{ .Vars }} sudo -E bash '{{ .Path }}'"
    inline = [
      "set -euo pipefail",
      "cloud-init status --wait",
      "export DEBIAN_FRONTEND=noninteractive",
      "mkdir -p /root/.ssh",
      "cp /home/ubuntu/packer/known_hosts /root/.ssh/",
      "cp /home/ubuntu/packer/known_hosts /home/ubuntu/.ssh/",
      "rm -rf /home/ubuntu/packer",
      "apt-get -y update",
      "apt-get -y install git",
      "git clone -b ${var.BRANCH} https://github.com/compiler-explorer/infra.git /infra",
      "cd /infra",
      "bash setup-clangd.sh", "rm -rf /infra/.git /root/.ssh /home/ubuntu/.ssh/known_hosts"
    ]
  }
}
