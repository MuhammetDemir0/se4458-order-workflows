output "region" {
  value = local.region
}

output "order_bucket" {
  description = "Upload order files to s3://<order_bucket>/incoming/<name>.json"
  value       = aws_s3_bucket.orders.bucket
}

output "incoming_prefix" {
  value = local.incoming_prefix
}

output "report_prefix" {
  value = local.report_prefix
}

output "notification_prefix" {
  value = local.notification_prefix
}

output "customers_table" {
  value = aws_dynamodb_table.customers.name
}

output "products_table" {
  value = aws_dynamodb_table.products.name
}

output "orders_table" {
  value = aws_dynamodb_table.orders.name
}

output "order_state_machine_arn" {
  value = aws_sfn_state_machine.order_processing.arn
}

output "report_state_machine_arn" {
  value = aws_sfn_state_machine.order_reporting.arn
}

output "event_rule_name" {
  value = aws_cloudwatch_event_rule.order_uploaded.name
}

output "report_schedule_name" {
  value = aws_scheduler_schedule.order_report.name
}

output "lambda_functions" {
  value = sort([for f in aws_lambda_function.fn : f.function_name])
}

output "console_links" {
  value = {
    order_workflow  = "https://${local.region}.console.aws.amazon.com/states/home?region=${local.region}#/statemachines/view/${aws_sfn_state_machine.order_processing.arn}"
    report_workflow = "https://${local.region}.console.aws.amazon.com/states/home?region=${local.region}#/statemachines/view/${aws_sfn_state_machine.order_reporting.arn}"
    dashboard       = "https://${local.region}.console.aws.amazon.com/cloudwatch/home?region=${local.region}#dashboards/dashboard/${aws_cloudwatch_dashboard.orders.dashboard_name}"
    bucket          = "https://s3.console.aws.amazon.com/s3/buckets/${aws_s3_bucket.orders.bucket}?region=${local.region}"
    dynamodb        = "https://${local.region}.console.aws.amazon.com/dynamodbv2/home?region=${local.region}#tables"
  }
}
