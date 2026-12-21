data "aws_caller_identity" "current" {}

data "aws_ssm_parameter" "ami" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

locals {
  params_arn = "arn:aws:ssm:${var.region}:${data.aws_caller_identity.current.account_id}:parameter/oncall-copilot/*"
}

# --- IAM: Session Manager access, plus read access to our own secrets only ---

resource "aws_iam_role" "this" {
  name = "oncall-copilot"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "ec2.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.this.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "secrets" {
  name = "read-oncall-copilot-parameters"
  role = aws_iam_role.this.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "ssm:GetParameter*"
        Resource = local.params_arn
      },
      {
        # AmazonSSMManagedInstanceCore allows ssm:GetParameter(s) on "*"; take that back.
        Effect      = "Deny"
        Action      = "ssm:GetParameter*"
        NotResource = local.params_arn
      },
      {
        Effect   = "Allow"
        Action   = "kms:Decrypt"
        Resource = "arn:aws:kms:${var.region}:${data.aws_caller_identity.current.account_id}:key/*"
        Condition = {
          StringEquals = { "kms:ViaService" = "ssm.${var.region}.amazonaws.com" }
          StringLike   = { "kms:EncryptionContext:PARAMETER_ARN" = local.params_arn }
        }
      },
    ]
  })
}

resource "aws_iam_instance_profile" "this" {
  name = "oncall-copilot"
  role = aws_iam_role.this.name
}

# --- Network: default VPC, nothing inbound (access is via Session Manager) ---

resource "aws_security_group" "this" {
  name        = "oncall-copilot"
  description = "No inbound; all outbound"
  ingress     = [] # explicit, so a rule added by hand shows up as drift

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# --- The single k3s node ---

resource "aws_instance" "this" {
  ami                    = data.aws_ssm_parameter.ami.insecure_value # a public AMI id, not a secret
  instance_type          = var.instance_type
  iam_instance_profile   = aws_iam_instance_profile.this.name
  vpc_security_group_ids = [aws_security_group.this.id]

  # user_data schedules "shutdown -h"; with this, shutting down deletes the instance and its disk.
  instance_initiated_shutdown_behavior = "terminate"

  # user_data only runs on first boot, so a changed git_ref/image_tag needs a new instance.
  user_data_replace_on_change = true
  user_data = templatefile("${path.module}/user_data.sh.tftpl", {
    region      = var.region
    git_ref     = var.git_ref
    image_tag   = var.image_tag
    max_minutes = var.max_hours * 60
  })

  credit_specification {
    cpu_credits = "standard" # in case instance_type is a burstable t3/t4g: never bill for unlimited bursts
  }

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1 # pods can't reach the instance role (hostNetwork pods still can)
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = 30
    encrypted             = true
    delete_on_termination = true
  }

  tags = { Name = "oncall-copilot" }

  lifecycle {
    ignore_changes = [ami] # a newer AL2023 AMI must not replace the running node
  }

  # The role must be usable before first boot reads the secrets.
  depends_on = [aws_iam_role_policy.secrets, aws_iam_role_policy_attachment.ssm]
}

# --- Budgets: they send email, they do not stop anything ---

resource "aws_budgets_budget" "this" {
  for_each = {
    cash = { limit = var.cash_budget_usd, include_credit = true }  # net of credits: real money
    burn = { limit = var.burn_budget_usd, include_credit = false } # gross usage: how fast credits go
  }

  name         = "oncall-copilot-${each.key}"
  budget_type  = "COST"
  time_unit    = "MONTHLY"
  limit_amount = tostring(each.value.limit)
  limit_unit   = "USD"

  cost_types {
    include_credit = each.value.include_credit
  }

  notification {
    notification_type          = "ACTUAL"
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    subscriber_email_addresses = [var.budget_email]
  }
}
