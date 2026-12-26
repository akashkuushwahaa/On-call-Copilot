variable "region" {
  type    = string
  default = "ap-south-1"
}

variable "instance_type" {
  description = "x86_64 with at least 8 GB (k3s, the stack and in-cluster Ollama). m7i-flex.large is on the Free plan's eligible list."
  type        = string
  default     = "m7i-flex.large"
}

variable "max_hours" {
  description = "The instance terminates itself this many hours after first boot (forgotten-destroy safety net)."
  type        = number
  default     = 4

  validation {
    condition     = var.max_hours >= 1 && var.max_hours <= 24 && floor(var.max_hours) == var.max_hours
    error_message = "max_hours must be a whole number from 1 to 24."
  }
}

variable "git_ref" {
  description = "Branch or tag of the public repo that the instance installs from."
  type        = string
  default     = "main"

  validation {
    condition     = can(regex("^[A-Za-z0-9._/-]+$", var.git_ref))
    error_message = "git_ref may only contain letters, digits, '.', '_', '/' and '-'."
  }
}

variable "image_tag" {
  description = "Tag of the GHCR images. Keep it in step with git_ref."
  type        = string
  default     = "latest"

  validation {
    condition     = can(regex("^[A-Za-z0-9._/-]+$", var.image_tag))
    error_message = "image_tag may only contain letters, digits, '.', '_', '/' and '-'."
  }
}

variable "budget_email" {
  description = "Where budget alerts go. Set TF_VAR_budget_email; never commit it."
  type        = string
}

variable "burn_budget_usd" {
  description = "Monthly budget on gross usage (credits not subtracted): catches a forgotten instance."
  type        = number
  default     = 10
}

variable "cash_budget_usd" {
  description = "Monthly budget on net cost after credits: any real spend once off the Free plan."
  type        = number
  default     = 1
}
