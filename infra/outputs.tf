output "instance_id" {
  value = aws_instance.this.id
}

output "ssm_command" {
  value = "aws ssm start-session --region ${var.region} --target ${aws_instance.this.id}"
}
