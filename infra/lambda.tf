# ---------------------------------------------------------------------------------------
# Lambda functions: one responsibility each, one IAM role each (least privilege)
# ---------------------------------------------------------------------------------------
locals {
  src_dir = "${path.module}/../src"

  common_env = {
    ORDERS_TABLE        = aws_dynamodb_table.orders.name
    CUSTOMERS_TABLE     = aws_dynamodb_table.customers.name
    PRODUCTS_TABLE      = aws_dynamodb_table.products.name
    ORDER_BUCKET        = aws_s3_bucket.orders.bucket
    NOTIFICATION_PREFIX = local.notification_prefix
    REPORT_PREFIX       = local.report_prefix
  }

  orders_arn    = aws_dynamodb_table.orders.arn
  customers_arn = aws_dynamodb_table.customers.arn
  products_arn  = aws_dynamodb_table.products.arn

  functions = {
    validate-order = {
      module      = "validate_order"
      description = "Reads the uploaded order file from S3 and validates its structure"
      env         = {}
      statements = [
        { actions = ["s3:GetObject"], resources = ["${aws_s3_bucket.orders.arn}/${local.incoming_prefix}*"] },
      ]
    }
    register-order = {
      module      = "register_order"
      description = "Idempotency gate: registers the order once per orderId"
      env         = {}
      statements = [
        { actions = ["dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:UpdateItem"], resources = [local.orders_arn] },
      ]
    }
    check-customer = {
      module      = "check_customer"
      description = "Checks customer eligibility in the Customers table"
      env         = {}
      statements = [
        { actions = ["dynamodb:GetItem"], resources = [local.customers_arn] },
      ]
    }
    check-product = {
      module      = "check_product"
      description = "Checks availability and current price of one order line"
      env         = {}
      statements = [
        { actions = ["dynamodb:GetItem"], resources = [local.products_arn] },
      ]
    }
    calculate-total = {
      module      = "calculate_total"
      description = "Pricing rules: subtotal, discount above 500 USD, delivery charge"
      env = {
        DISCOUNT_THRESHOLD    = "500"
        DISCOUNT_RATE         = "0.10"
        EXPRESS_DELIVERY_FEE  = "15"
        STANDARD_DELIVERY_FEE = "0"
      }
      statements = []
    }
    reserve-inventory = {
      module      = "reserve_inventory"
      description = "Atomically reserves stock and stores order items with purchase-time prices"
      env         = {}
      statements = [
        { actions = ["dynamodb:UpdateItem", "dynamodb:PutItem", "dynamodb:GetItem"], resources = [local.orders_arn] },
        { actions = ["dynamodb:UpdateItem"], resources = [local.products_arn] },
      ]
    }
    process-payment = {
      module      = "process_payment"
      description = "Simulated idempotent payment provider (charge and refund)"
      env         = { TEMPORARY_FAILURES = tostring(var.payment_temporary_failures) }
      statements = [
        { actions = ["dynamodb:GetItem", "dynamodb:UpdateItem"], resources = [local.orders_arn] },
      ]
    }
    finalize-order = {
      module      = "finalize_order"
      description = "Persists the final order status and commits or releases the reservation"
      env         = {}
      statements = [
        { actions = ["dynamodb:GetItem", "dynamodb:UpdateItem", "dynamodb:PutItem", "dynamodb:Query"], resources = [local.orders_arn] },
        { actions = ["dynamodb:UpdateItem"], resources = [local.products_arn] },
      ]
    }
    send-notification = {
      module      = "send_notification"
      description = "Simulated customer e-mail written to the S3 notification outbox"
      env         = {}
      statements = [
        { actions = ["dynamodb:GetItem"], resources = [local.customers_arn] },
        { actions = ["dynamodb:UpdateItem"], resources = [local.orders_arn] },
        { actions = ["s3:PutObject"], resources = ["${aws_s3_bucket.orders.arn}/${local.notification_prefix}*"] },
      ]
    }
    aggregate-orders = {
      module      = "aggregate_orders"
      description = "Aggregates processed orders of one reporting period"
      env         = { REPORT_PERIOD_MINUTES = tostring(var.report_period_minutes) }
      statements = [
        { actions = ["dynamodb:Query"], resources = ["${local.orders_arn}/index/processedDate-processedAt-index"] },
      ]
    }
  }
}

# Shared helper code (orderlib) as a layer -------------------------------------------------
data "archive_file" "layer" {
  type        = "zip"
  source_dir  = "${local.src_dir}/layer"
  output_path = "${path.module}/build/orderlib-layer.zip"
  excludes    = ["**/__pycache__/**", "**/*.pyc"]
}

resource "aws_lambda_layer_version" "orderlib" {
  layer_name               = "${local.name}-orderlib"
  filename                 = data.archive_file.layer.output_path
  source_code_hash         = data.archive_file.layer.output_base64sha256
  compatible_runtimes      = ["python3.13"]
  compatible_architectures = ["arm64"]
  description              = "Shared code: interfaces, repositories, input checks, errors, money"
}

data "archive_file" "fn" {
  for_each    = local.functions
  type        = "zip"
  source_dir  = "${local.src_dir}/functions/${each.value.module}"
  output_path = "${path.module}/build/${each.key}.zip"
  excludes    = ["**/__pycache__/**", "**/*.pyc"]
}

# IAM ---------------------------------------------------------------------------------------
data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "fn" {
  for_each           = local.functions
  name               = "${local.name}-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

resource "aws_iam_role_policy_attachment" "fn_logs" {
  for_each   = local.functions
  role       = aws_iam_role.fn[each.key].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy_attachment" "fn_xray" {
  for_each   = local.functions
  role       = aws_iam_role.fn[each.key].name
  policy_arn = "arn:aws:iam::aws:policy/AWSXRayDaemonWriteAccess"
}

data "aws_iam_policy_document" "fn" {
  for_each = { for k, v in local.functions : k => v if length(v.statements) > 0 }

  dynamic "statement" {
    for_each = each.value.statements
    content {
      actions   = statement.value.actions
      resources = statement.value.resources
    }
  }
}

resource "aws_iam_role_policy" "fn" {
  for_each = data.aws_iam_policy_document.fn
  name     = "least-privilege"
  role     = aws_iam_role.fn[each.key].id
  policy   = each.value.json
}

# Functions ---------------------------------------------------------------------------------
resource "aws_cloudwatch_log_group" "fn" {
  for_each          = local.functions
  name              = "/aws/lambda/${local.name}-${each.key}"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "fn" {
  for_each = local.functions

  function_name    = "${local.name}-${each.key}"
  description      = each.value.description
  role             = aws_iam_role.fn[each.key].arn
  runtime          = "python3.13"
  architectures    = ["arm64"] # Graviton: ~20% cheaper per GB-second than x86
  handler          = "${each.value.module}.handler"
  filename         = data.archive_file.fn[each.key].output_path
  source_code_hash = data.archive_file.fn[each.key].output_base64sha256
  layers           = [aws_lambda_layer_version.orderlib.arn]
  memory_size      = 256
  timeout          = each.key == "aggregate-orders" ? 60 : 15

  environment {
    variables = merge(local.common_env, each.value.env)
  }

  tracing_config {
    mode = "Active"
  }

  depends_on = [
    aws_cloudwatch_log_group.fn,
    aws_iam_role_policy_attachment.fn_logs,
  ]
}
