# ---------------------------------------------------------------------------------------
# S3: incoming order files, notification outbox and generated reports (not a database)
# ---------------------------------------------------------------------------------------
resource "aws_s3_bucket" "orders" {
  bucket        = "${local.name}-${local.account_id}-${local.region}"
  force_destroy = true # demo environment: `terraform destroy` also empties the bucket
}

resource "aws_s3_bucket_public_access_block" "orders" {
  bucket                  = aws_s3_bucket.orders.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "orders" {
  bucket = aws_s3_bucket.orders.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "orders" {
  bucket = aws_s3_bucket.orders.id

  rule {
    id     = "expire-notification-outbox"
    status = "Enabled"
    filter {
      prefix = local.notification_prefix
    }
    expiration {
      days = 30
    }
  }
}

# Send every S3 event of this bucket to the default EventBridge bus. Filtering happens in
# the EventBridge rule (see eventbridge.tf), not here.
resource "aws_s3_bucket_notification" "orders" {
  bucket      = aws_s3_bucket.orders.id
  eventbridge = true
}

# ---------------------------------------------------------------------------------------
# DynamoDB (on-demand). Data model: see database/data-model.md
# ---------------------------------------------------------------------------------------
resource "aws_dynamodb_table" "customers" {
  name         = "${local.name}-customers"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "customerId"

  attribute {
    name = "customerId"
    type = "S"
  }
}

resource "aws_dynamodb_table" "products" {
  name         = "${local.name}-products"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "productId"

  attribute {
    name = "productId"
    type = "S"
  }
}

# Item collection per order: sk = ORDER (header), ITEM#<productId> (order items with the
# price at the time of purchase) and PAYMENT (payment / idempotency record).
resource "aws_dynamodb_table" "orders" {
  name         = "${local.name}-orders"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "orderId"
  range_key    = "sk"

  attribute {
    name = "orderId"
    type = "S"
  }
  attribute {
    name = "sk"
    type = "S"
  }
  attribute {
    name = "processedDate"
    type = "S"
  }
  attribute {
    name = "processedAt"
    type = "S"
  }

  # Sparse reporting index: only order headers with a final status have processedDate.
  global_secondary_index {
    name            = "processedDate-processedAt-index"
    projection_type = "INCLUDE"
    key_schema {
      attribute_name = "processedDate"
      key_type       = "HASH"
    }
    key_schema {
      attribute_name = "processedAt"
      key_type       = "RANGE"
    }
    non_key_attributes = [
      "status", "totalAmount", "rejectionCode", "totalQuantity", "customerId"
    ]
  }
}
