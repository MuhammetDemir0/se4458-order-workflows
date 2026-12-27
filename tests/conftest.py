"""Test fixtures: in-memory DynamoDB and S3 (moto) shaped like the Terraform resources."""

import importlib
import json
import sys
from decimal import Decimal
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src" / "layer" / "python"))
for fn_dir in (ROOT / "src" / "functions").iterdir():
    sys.path.insert(0, str(fn_dir))

ENV = {
    "AWS_DEFAULT_REGION": "eu-central-1",
    "AWS_ACCESS_KEY_ID": "testing",
    "AWS_SECRET_ACCESS_KEY": "testing",
    "ORDERS_TABLE": "test-orders",
    "CUSTOMERS_TABLE": "test-customers",
    "PRODUCTS_TABLE": "test-products",
    "ORDER_BUCKET": "test-order-bucket",
    "NOTIFICATION_PREFIX": "notifications/",
    "REPORT_PREFIX": "reports/",
    "TEMPORARY_FAILURES": "2",
}


@pytest.fixture
def aws(monkeypatch):
    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    with mock_aws():
        from orderlib import aws as aws_helpers

        aws_helpers.reset()
        ddb = boto3.resource("dynamodb", region_name="eu-central-1")
        ddb.create_table(
            TableName=ENV["CUSTOMERS_TABLE"],
            KeySchema=[{"AttributeName": "customerId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "customerId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        ddb.create_table(
            TableName=ENV["PRODUCTS_TABLE"],
            KeySchema=[{"AttributeName": "productId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "productId", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        ddb.create_table(
            TableName=ENV["ORDERS_TABLE"],
            KeySchema=[{"AttributeName": "orderId", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            AttributeDefinitions=[
                {"AttributeName": "orderId", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
                {"AttributeName": "processedDate", "AttributeType": "S"},
                {"AttributeName": "processedAt", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "processedDate-processedAt-index",
                    "KeySchema": [
                        {"AttributeName": "processedDate", "KeyType": "HASH"},
                        {"AttributeName": "processedAt", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("s3", region_name="eu-central-1").create_bucket(
            Bucket=ENV["ORDER_BUCKET"], CreateBucketConfiguration={"LocationConstraint": "eu-central-1"}
        )
        _seed(ddb)
        yield ddb
        aws_helpers.reset()


def _seed(ddb):
    seed = ROOT / "database" / "seed"
    customers = ddb.Table(ENV["CUSTOMERS_TABLE"])
    for c in json.loads((seed / "customers.json").read_text(encoding="utf-8")):
        customers.put_item(Item=c)
    products = ddb.Table(ENV["PRODUCTS_TABLE"])
    for p in json.loads((seed / "products.json").read_text(encoding="utf-8")):
        products.put_item(Item={**p, "unitPrice": Decimal(p["unitPrice"]), "reservedQuantity": 0, "soldQuantity": 0})


@pytest.fixture
def fn():
    """Import a Lambda module by name, e.g. fn('validate_order')."""
    return importlib.import_module


def product(ddb, product_id):
    return ddb.Table(ENV["PRODUCTS_TABLE"]).get_item(Key={"productId": product_id})["Item"]


def order_item(ddb, order_id, sk="ORDER"):
    return ddb.Table(ENV["ORDERS_TABLE"]).get_item(Key={"orderId": order_id, "sk": sk}).get("Item")
