"""Load the sample customers and products into DynamoDB.

    python scripts/seed_data.py            # upsert customers and products (resets stock and prices)
    python scripts/seed_data.py --reset    # also delete all orders and the S3 incoming/notification files

Seed files: database/seed/customers.json, database/seed/products.json
"""

import argparse
import json
from datetime import UTC, datetime
from decimal import Decimal

from common import ROOT, client, outputs, table

SEED = ROOT / "database" / "seed"


def now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def seed_customers():
    customers = json.loads((SEED / "customers.json").read_text(encoding="utf-8"))
    with table("customers_table").batch_writer() as batch:
        for c in customers:
            batch.put_item(Item={k: v for k, v in c.items() if v != "" or k == "email"})
    print(f"customers: {len(customers)} items written")


def seed_products():
    products = json.loads((SEED / "products.json").read_text(encoding="utf-8"))
    with table("products_table").batch_writer() as batch:
        for p in products:
            batch.put_item(
                Item={
                    **p,
                    "unitPrice": Decimal(p["unitPrice"]),
                    "availableQuantity": int(p["availableQuantity"]),
                    "reservedQuantity": 0,
                    "soldQuantity": 0,
                    "updatedAt": now(),
                }
            )
    print(f"products: {len(products)} items written")


def reset_orders():
    orders = table("orders_table")
    deleted = 0
    scan_kwargs = {"ProjectionExpression": "orderId, sk"}
    with orders.batch_writer() as batch:
        while True:
            page = orders.scan(**scan_kwargs)
            for item in page["Items"]:
                batch.delete_item(Key={"orderId": item["orderId"], "sk": item["sk"]})
                deleted += 1
            if "LastEvaluatedKey" not in page:
                break
            scan_kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    print(f"orders: {deleted} items deleted")

    s3 = client("s3")
    bucket = outputs()["order_bucket"]
    for prefix in (outputs()["incoming_prefix"], outputs()["notification_prefix"]):
        keys = []
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
            keys += [{"Key": o["Key"]} for o in page.get("Contents", [])]
        for i in range(0, len(keys), 1000):
            s3.delete_objects(Bucket=bucket, Delete={"Objects": keys[i : i + 1000], "Quiet": True})
        print(f"s3://{bucket}/{prefix}: {len(keys)} objects deleted")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reset", action="store_true", help="delete all orders and incoming/notification files first")
    args = parser.parse_args()
    if args.reset:
        reset_orders()
    seed_customers()
    seed_products()


if __name__ == "__main__":
    main()
