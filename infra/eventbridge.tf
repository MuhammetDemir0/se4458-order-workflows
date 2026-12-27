# ---------------------------------------------------------------------------------------
# Event-driven trigger: S3 "Object Created" -> EventBridge rule -> order workflow
# ---------------------------------------------------------------------------------------
resource "aws_cloudwatch_event_rule" "order_uploaded" {
  name        = "${local.name}-order-file-uploaded"
  description = "Starts the order workflow for new ${local.incoming_prefix}*.json objects only (prevents recursive or unrelated executions)"
  # The pattern lives in eventbridge/order-file-uploaded.pattern.json (submitted configuration)
  event_pattern = templatefile("${path.module}/../eventbridge/order-file-uploaded.pattern.json", {
    bucket_name     = aws_s3_bucket.orders.bucket
    incoming_prefix = local.incoming_prefix
  })
}

data "aws_iam_policy_document" "events_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "events" {
  name               = "${local.name}-eventbridge-start-order"
  assume_role_policy = data.aws_iam_policy_document.events_assume.json
}

resource "aws_iam_role_policy" "events" {
  name = "start-order-workflow"
  role = aws_iam_role.events.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "states:StartExecution"
      Resource = aws_sfn_state_machine.order_processing.arn
    }]
  })
}

# Events that EventBridge cannot deliver (e.g. StartExecution throttled for 24 h) are kept
# here instead of being lost, so no uploaded order silently disappears.
resource "aws_sqs_queue" "order_events_dlq" {
  name                      = "${local.name}-order-events-dlq"
  message_retention_seconds = 1209600 # 14 days
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue_policy" "order_events_dlq" {
  queue_url = aws_sqs_queue.order_events_dlq.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "events.amazonaws.com" }
      Action    = "sqs:SendMessage"
      Resource  = aws_sqs_queue.order_events_dlq.arn
      Condition = { ArnEquals = { "aws:SourceArn" = aws_cloudwatch_event_rule.order_uploaded.arn } }
    }]
  })
}

resource "aws_cloudwatch_event_target" "start_order_workflow" {
  rule     = aws_cloudwatch_event_rule.order_uploaded.name
  arn      = aws_sfn_state_machine.order_processing.arn
  role_arn = aws_iam_role.events.arn

  retry_policy {
    maximum_event_age_in_seconds = 86400
    maximum_retry_attempts       = 185
  }

  dead_letter_config {
    arn = aws_sqs_queue.order_events_dlq.arn
  }
}

# ---------------------------------------------------------------------------------------
# Scheduled trigger: EventBridge Scheduler -> reporting workflow
# ---------------------------------------------------------------------------------------
locals {
  # eventbridge/report-schedule.json is the submitted Scheduler configuration and the
  # single source of truth for the values below.
  report_schedule = jsondecode(templatefile("${path.module}/../eventbridge/report-schedule.json", {
    schedule_name       = "${local.name}-order-report"
    schedule_expression = var.report_schedule_expression
    timezone            = var.report_schedule_timezone
    state               = var.report_schedule_enabled ? "ENABLED" : "DISABLED"
    state_machine_arn   = aws_sfn_state_machine.order_reporting.arn
    role_arn            = aws_iam_role.scheduler.arn
    period_minutes      = var.report_period_minutes
  }))
}

data "aws_iam_policy_document" "scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "scheduler" {
  name               = "${local.name}-scheduler-start-report"
  assume_role_policy = data.aws_iam_policy_document.scheduler_assume.json
}

resource "aws_iam_role_policy" "scheduler" {
  name = "start-report-workflow"
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "states:StartExecution"
      Resource = aws_sfn_state_machine.order_reporting.arn
    }]
  })
}

resource "aws_scheduler_schedule" "order_report" {
  name                         = local.report_schedule.Name
  description                  = local.report_schedule.Description
  schedule_expression          = local.report_schedule.ScheduleExpression
  schedule_expression_timezone = local.report_schedule.ScheduleExpressionTimezone
  state                        = local.report_schedule.State

  flexible_time_window {
    mode = local.report_schedule.FlexibleTimeWindow.Mode
  }

  target {
    arn      = local.report_schedule.Target.Arn
    role_arn = local.report_schedule.Target.RoleArn
    # jsonencode writes < and > as \u003c and \u003e; Scheduler only replaces the literal
    # <aws.scheduler.*> keywords, so the characters are restored here.
    input = replace(replace(jsonencode(local.report_schedule.Target.Input), "\\u003c", "<"), "\\u003e", ">")

    retry_policy {
      maximum_retry_attempts       = local.report_schedule.Target.RetryPolicy.MaximumRetryAttempts
      maximum_event_age_in_seconds = local.report_schedule.Target.RetryPolicy.MaximumEventAgeInSeconds
    }
  }

  depends_on = [aws_iam_role_policy.scheduler]
}
