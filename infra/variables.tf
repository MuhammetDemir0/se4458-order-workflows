variable "aws_region" {
  description = "AWS region to deploy into."
  type        = string
  default     = "eu-central-1"
}

variable "project_name" {
  description = "Prefix for every resource name."
  type        = string
  default     = "se4458-orders"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,24}$", var.project_name))
    error_message = "Use 3-25 lowercase letters, digits or hyphens."
  }
}

variable "report_schedule_expression" {
  description = "EventBridge Scheduler expression. Demo: rate(5 minutes). Production: cron(0 23 * * ? *) with report_period_minutes = 1440."
  type        = string
  default     = "rate(5 minutes)"
}

variable "report_period_minutes" {
  description = "Length of the reported period. Must equal the schedule interval so that periods are back to back."
  type        = number
  default     = 5

  validation {
    condition     = var.report_period_minutes >= 1 && var.report_period_minutes <= 10080
    error_message = "Between 1 minute and 7 days."
  }
}

variable "report_schedule_timezone" {
  description = "Time zone used to evaluate cron expressions (the company is in Turkey)."
  type        = string
  default     = "Europe/Istanbul"
}

variable "report_schedule_enabled" {
  description = "Set to false to stop the scheduled reports without destroying anything."
  type        = bool
  default     = true
}

variable "payment_temporary_failures" {
  description = "How many times the simulated payment provider fails for paymentToken tok_temporary_failure before it succeeds."
  type        = number
  default     = 2
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention for Lambda and Step Functions logs."
  type        = number
  default     = 14
}

variable "sfn_log_level" {
  description = "Step Functions execution logging level. ALL for the demo, ERROR in production to reduce log cost."
  type        = string
  default     = "ALL"
}

variable "alert_email" {
  description = "E-mail for the monthly budget alert. Leave empty to skip the budget."
  type        = string
  default     = ""
}

variable "monthly_budget_usd" {
  description = "Monthly cost budget (USD) that triggers the alert e-mail."
  type        = number
  default     = 5
}
