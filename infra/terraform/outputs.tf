output "instance_id" {
  description = "ID da instância EC2"
  value       = data.aws_instance.bot_server.id
}

output "instance_public_ip" {
  description = "IP público da instância"
  value       = data.aws_instance.bot_server.public_ip
}

output "instance_private_ip" {
  description = "IP privado da instância"
  value       = data.aws_instance.bot_server.private_ip
}

output "instance_az" {
  description = "Availability Zone"
  value       = data.aws_instance.bot_server.availability_zone
}

output "ssh_command" {
  description = "Comando SSH para acessar a instância"
  value       = "ssh -i ${var.ssh_private_key_path} ${var.ssh_user}@${data.aws_instance.bot_server.public_ip}"
}

output "deploy_command" {
  description = "Comando para fazer deploy"
  value       = "bash infra/deploy/deploy.sh ${data.aws_instance.bot_server.public_ip} ${var.ssh_user} ${var.ssh_private_key_path} ${var.app_dir}"
}
