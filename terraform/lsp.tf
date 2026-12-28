locals {
  lsp_test_image_id = ""
}

resource "aws_instance" "lsp_test" {
  count                       = local.lsp_test_image_id == "" ? 0 : 1
  ami                         = local.lsp_test_image_id
  instance_type               = "m7a.large"
  key_name                    = "mattgodbolt"
  subnet_id                   = local.admin_subnet
  vpc_security_group_ids      = [aws_security_group.CompilerExplorer.id]
  associate_public_ip_address = true

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
    instance_metadata_tags      = "enabled"
  }

  tags = {
    Name        = "lsp-clangd-test"
    Environment = "lsp"
  }
}
