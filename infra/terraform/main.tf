terraform {
  required_version = ">= 1.5"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

# ── Localiza a instância EC2 existente ────────────────────────────────────────
# Usa instance_id se fornecido, caso contrário busca por tag Name.

data "aws_instance" "bot_server" {
  # Se instance_id for fornecido, usa diretamente
  instance_id = var.instance_id != "" ? var.instance_id : null

  dynamic "filter" {
    for_each = var.instance_id == "" ? [1] : []
    content {
      name   = "tag:Name"
      values = [var.instance_tag_name]
    }
  }

  dynamic "filter" {
    for_each = var.instance_id == "" ? [1] : []
    content {
      name   = "instance-state-name"
      values = ["running"]
    }
  }
}

# ── Security Group: garante porta SSH acessível (referência, não cria) ────────
data "aws_security_groups" "bot_sg" {
  filter {
    name   = "tag:Name"
    values = ["*bot*"]
  }

  filter {
    name   = "vpc-id"
    values = [data.aws_instance.bot_server.vpc_id]
  }
}
