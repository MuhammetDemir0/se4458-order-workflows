# Copy to terraform.tfvars (git-ignored) and adjust.
aws_region   = "eu-central-1"
project_name = "se4458-orders"

# Demo: a report every 5 minutes covering the previous 5 minutes.
report_schedule_expression = "rate(5 minutes)"
report_period_minutes      = 5
report_schedule_enabled    = true

# Production alternative: every night at 23:00 Istanbul time covering the last 24 hours.
# report_schedule_expression = "cron(0 23 * * ? *)"
# report_period_minutes      = 1440

# Budget alert (optional). Leave empty to skip.
alert_email        = ""
monthly_budget_usd = 5
