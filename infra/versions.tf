terraform {
  required_version = ">= 1.11" # S3 native locking (use_lockfile)

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
  }

  # The bucket comes from: terraform init -backend-config="bucket=..."
  backend "s3" {
    key          = "oncall-copilot/terraform.tfstate"
    region       = "ap-south-1"
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = { Project = "oncall-copilot" }
  }
}
