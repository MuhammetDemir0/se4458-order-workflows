terraform {
  required_version = ">= 1.6"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.4"
    }
  }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project = var.project_name
      Course  = "SE4458-Assignment3"
    }
  }
}

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.region
  name       = var.project_name

  # Paths inside the order bucket. Only incoming/*.json starts the workflow; everything
  # the system writes itself (notifications, reports) lives under other prefixes.
  incoming_prefix     = "incoming/"
  notification_prefix = "notifications/"
  report_prefix       = "reports/"
}
