# ---------------------------------------------------------------------------------------
# Step Functions: order processing + scheduled reporting (both STANDARD, see README §5)
# ---------------------------------------------------------------------------------------
locals {
  fn_arns = { for k, f in aws_lambda_function.fn : "${replace(k, "-", "_")}_arn" => f.arn }
}

data "aws_iam_policy_document" "sfn_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["states.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

# Permissions every state machine needs for logging to CloudWatch and X-Ray tracing.
data "aws_iam_policy_document" "sfn_observability" {
  statement {
    actions = [
      "logs:CreateLogDelivery", "logs:GetLogDelivery", "logs:UpdateLogDelivery", "logs:DeleteLogDelivery",
      "logs:ListLogDeliveries", "logs:PutResourcePolicy", "logs:DescribeResourcePolicies", "logs:DescribeLogGroups",
    ]
    resources = ["*"] # these log-delivery APIs do not support resource-level permissions
  }
  statement {
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets"]
    resources = ["*"]
  }
}

# Order processing -------------------------------------------------------------------------
resource "aws_iam_role" "order_sfn" {
  name               = "${local.name}-order-processing-sfn"
  assume_role_policy = data.aws_iam_policy_document.sfn_assume.json
}

data "aws_iam_policy_document" "order_sfn" {
  source_policy_documents = [data.aws_iam_policy_document.sfn_observability.json]

  statement {
    sid     = "InvokeOrderLambdas"
    actions = ["lambda:InvokeFunction"]
    resources = flatten([
      for k in ["validate-order", "register-order", "check-customer", "check-product", "calculate-total",
      "reserve-inventory", "process-payment", "finalize-order", "send-notification"] :
      [aws_lambda_function.fn[k].arn, "${aws_lambda_function.fn[k].arn}:*"]
    ])
  }
  statement {
    sid       = "RecordNotificationFailure"
    actions   = ["dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.orders.arn]
  }
}

resource "aws_iam_role_policy" "order_sfn" {
  name   = "order-processing"
  role   = aws_iam_role.order_sfn.id
  policy = data.aws_iam_policy_document.order_sfn.json
}

resource "aws_cloudwatch_log_group" "order_sfn" {
  name              = "/aws/vendedlogs/states/${local.name}-order-processing"
  retention_in_days = var.log_retention_days
}

resource "aws_sfn_state_machine" "order_processing" {
  name     = "${local.name}-order-processing"
  type     = "STANDARD"
  role_arn = aws_iam_role.order_sfn.arn

  definition = templatefile("${path.module}/../statemachines/order-processing.asl.json", merge(local.fn_arns, {
    orders_table = aws_dynamodb_table.orders.name
  }))

  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.order_sfn.arn}:*"
    include_execution_data = true
    level                  = var.sfn_log_level
  }

  tracing_configuration {
    enabled = true
  }

  depends_on = [aws_iam_role_policy.order_sfn]
}

# Reporting ---------------------------------------------------------------------------------
resource "aws_iam_role" "report_sfn" {
  name               = "${local.name}-order-reporting-sfn"
  assume_role_policy = data.aws_iam_policy_document.sfn_assume.json
}

data "aws_iam_policy_document" "report_sfn" {
  source_policy_documents = [data.aws_iam_policy_document.sfn_observability.json]

  statement {
    sid       = "InvokeAggregateLambda"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.fn["aggregate-orders"].arn, "${aws_lambda_function.fn["aggregate-orders"].arn}:*"]
  }
  statement {
    sid       = "StoreReport"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.orders.arn}/${local.report_prefix}*"]
  }
}

resource "aws_iam_role_policy" "report_sfn" {
  name   = "order-reporting"
  role   = aws_iam_role.report_sfn.id
  policy = data.aws_iam_policy_document.report_sfn.json
}

resource "aws_cloudwatch_log_group" "report_sfn" {
  name              = "/aws/vendedlogs/states/${local.name}-order-reporting"
  retention_in_days = var.log_retention_days
}

resource "aws_sfn_state_machine" "order_reporting" {
  name     = "${local.name}-order-reporting"
  type     = "STANDARD"
  role_arn = aws_iam_role.report_sfn.arn

  definition = templatefile("${path.module}/../statemachines/order-reporting.asl.json", {
    aggregate_orders_arn = aws_lambda_function.fn["aggregate-orders"].arn
    bucket_name          = aws_s3_bucket.orders.bucket
  })

  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.report_sfn.arn}:*"
    include_execution_data = true
    level                  = var.sfn_log_level
  }

  tracing_configuration {
    enabled = true
  }

  depends_on = [aws_iam_role_policy.report_sfn]
}
