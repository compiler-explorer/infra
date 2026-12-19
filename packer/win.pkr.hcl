packer {
  required_plugins {
    amazon = {
      source  = "github.com/hashicorp/amazon"
      version = "~> 1"
    }
  }
}

variable "MY_ACCESS_KEY" {
  type    = string
  default = ""
}

variable "MY_SECRET_KEY" {
  type    = string
  default = ""
}

data "amazon-ami" "Server2022" {
  access_key = "${var.MY_ACCESS_KEY}"
  filters = {
    name = "Windows_Server-2022-English-Core-Base-*"
  }
  most_recent = true
  owners      = ["801119661308"]
  region      = "us-east-1"
  secret_key  = "${var.MY_SECRET_KEY}"
}

locals {
  timestamp = regex_replace(timestamp(), "[- TZ:]", "")
  # Single source of truth for the Node version, shared with the Linux setup scripts.
  node_version = trimspace(file("${path.cwd}/node-version"))
}

source "amazon-ebs" "Server2022" {
  access_key           = "${var.MY_ACCESS_KEY}"
  ami_name             = "compiler-explorer windows packer @ ${local.timestamp}"
  communicator         = "winrm"
  iam_instance_profile = "XaniaBlog"
  instance_type        = "c5.xlarge"
  region               = "us-east-1"
  secret_key           = "${var.MY_SECRET_KEY}"
  source_ami           = "${data.amazon-ami.Server2022.id}"
  subnet_id            = "subnet-1df1e135"
  tags = {
    Site       = "CompilerExplorer"
    AmiCleanup = "auto"
  }
  # WinRM can't go through Session Manager: packer makes a group for this build admitting only its own public IP.
  temporary_security_group_source_public_ip = true
  user_data_file                            = "./packer/SetUpWinRM.ps1"
  vpc_id                                    = "vpc-17209172"
  winrm_insecure                            = true
  winrm_use_ssl                             = true
  winrm_username                            = "Administrator"
}

build {
  sources = ["source.amazon-ebs.Server2022"]

  provisioner "powershell" {
    environment_vars = ["NODE_VERSION=${local.node_version}"]
    scripts          = ["./packer/InstallPwsh.ps1", "./packer/InstallTools.ps1"]
  }

}
