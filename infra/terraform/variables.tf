variable "aws_region" {
  description = "Região AWS da VM existente"
  type        = string
  default     = "ap-southeast-1"   # Singapura
}

variable "instance_id" {
  description = "ID da instância EC2 já existente (ex: i-0abc1234def56789)"
  type        = string
  default     = ""
}

variable "instance_tag_name" {
  description = "Tag Name da instância EC2 (usado se instance_id não for fornecido)"
  type        = string
  default     = "bot-server"
}

variable "ssh_user" {
  description = "Usuário SSH da instância (ex: ubuntu, ec2-user)"
  type        = string
  default     = "ubuntu"
}

variable "ssh_private_key_path" {
  description = "Caminho local da chave SSH privada"
  type        = string
  default     = "~/.ssh/id_rsa"
}

variable "app_dir" {
  description = "Diretório de deploy na VM"
  type        = string
  default     = "/opt/bot_tendencia"
}

variable "env_file_local_path" {
  description = "Caminho local do arquivo .env para upload"
  type        = string
  default     = ".env"
}

variable "service_name" {
  description = "Nome do serviço systemd"
  type        = string
  default     = "bot-tendencia"
}
