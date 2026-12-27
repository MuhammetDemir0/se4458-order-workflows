# ---------------------------------------------------------------------------------------
# Monitoring dashboard and cost guard-rail
# ---------------------------------------------------------------------------------------
locals {
  sfn_metrics = ["ExecutionsStarted", "ExecutionsSucceeded", "ExecutionsFailed", "ExecutionsTimedOut"]

  dashboard_widgets = [
    {
      type = "metric", x = 0, y = 0, width = 12, height = 6
      properties = {
        title   = "Order processing executions (failed = rejected or technical failure)"
        region  = local.region, stat = "Sum", period = 300, view = "timeSeries"
        metrics = [for m in local.sfn_metrics : ["AWS/States", m, "StateMachineArn", aws_sfn_state_machine.order_processing.arn]]
      }
    },
    {
      type = "metric", x = 12, y = 0, width = 12, height = 6
      properties = {
        title   = "Reporting executions (EventBridge Scheduler)"
        region  = local.region, stat = "Sum", period = 300, view = "timeSeries"
        metrics = [for m in local.sfn_metrics : ["AWS/States", m, "StateMachineArn", aws_sfn_state_machine.order_reporting.arn]]
      }
    },
    {
      type = "metric", x = 0, y = 6, width = 12, height = 6
      properties = {
        title   = "Lambda errors per function (includes simulated payment failures)"
        region  = local.region, stat = "Sum", period = 300, view = "timeSeries"
        metrics = [for k, f in aws_lambda_function.fn : ["AWS/Lambda", "Errors", "FunctionName", f.function_name]]
      }
    },
    {
      type = "metric", x = 12, y = 6, width = 12, height = 6
      properties = {
        title   = "Lambda duration p95 (ms)"
        region  = local.region, stat = "p95", period = 300, view = "timeSeries"
        metrics = [for k, f in aws_lambda_function.fn : ["AWS/Lambda", "Duration", "FunctionName", f.function_name]]
      }
    },
    {
      type = "metric", x = 0, y = 12, width = 12, height = 6
      properties = {
        title  = "DynamoDB write units and throttling"
        region = local.region, stat = "Sum", period = 300, view = "timeSeries"
        metrics = concat(
          [for t in [aws_dynamodb_table.orders, aws_dynamodb_table.products] : ["AWS/DynamoDB", "ConsumedWriteCapacityUnits", "TableName", t.name]],
          [for t in [aws_dynamodb_table.orders, aws_dynamodb_table.products] : ["AWS/DynamoDB", "ThrottledRequests", "TableName", t.name]]
        )
      }
    },
    {
      type = "metric", x = 12, y = 12, width = 12, height = 6
      properties = {
        title   = "Undeliverable S3 events (EventBridge DLQ) - should stay 0"
        region  = local.region, stat = "Maximum", period = 300, view = "timeSeries"
        metrics = [["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", aws_sqs_queue.order_events_dlq.name]]
      }
    },
    {
      type = "log", x = 0, y = 18, width = 24, height = 8
      properties = {
        title  = "Order events from all Lambda functions (structured logs)"
        region = local.region
        view   = "table"
        query  = "SOURCE '${aws_cloudwatch_log_group.fn["finalize-order"].name}' | SOURCE '${aws_cloudwatch_log_group.fn["process-payment"].name}' | SOURCE '${aws_cloudwatch_log_group.fn["register-order"].name}' | fields @timestamp, event, orderId, status, attempt, reason | filter ispresent(event) | sort @timestamp desc | limit 50"
      }
    },
  ]
}

resource "aws_cloudwatch_dashboard" "orders" {
  dashboard_name = "${local.name}-dashboard"
  dashboard_body = jsonencode({ widgets = local.dashboard_widgets })
}

resource "aws_budgets_budget" "monthly" {
  count        = var.alert_email == "" ? 0 : 1
  name         = "${local.name}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.alert_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.alert_email]
  }
}
