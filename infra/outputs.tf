output "instance_id" {
  value = aws_instance.node.id
}

output "public_ip" {
  description = "Outbound address of the node. Nothing listens on it."
  value       = aws_instance.node.public_ip
  sensitive   = true # kept out of the public apply log
}

output "ssm_session" {
  description = "Shell on the node (needs the AWS CLI and the Session Manager plugin)."
  value       = "aws ssm start-session --region ${var.region} --target ${aws_instance.node.id}"
}
