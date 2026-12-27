"""Order headers and order items."""

from datetime import timedelta

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from orderlib import aws
from orderlib.repositories._dynamo import header_key, is_condition_failure, translate_errors
from orderlib.util import ITEM_SK_PREFIX, ORDER_SK, iso

REPORT_INDEX = "processedDate-processedAt-index"


class DynamoOrderRepository:
    def get(self, order_id):
        with translate_errors():
            return aws.orders_table().get_item(Key=header_key(order_id), ConsistentRead=True).get("Item")

    def get_items(self, order_id):
        condition = Key("orderId").eq(order_id) & Key("sk").begins_with(ITEM_SK_PREFIX)
        with translate_errors():
            return aws.orders_table().query(KeyConditionExpression=condition, ConsistentRead=True)["Items"]

    def create(self, header):
        with translate_errors():
            try:
                aws.orders_table().put_item(
                    Item={**header, "sk": ORDER_SK},
                    ConditionExpression="attribute_not_exists(orderId)",
                )
            except ClientError as exc:
                if is_condition_failure(exc):
                    return False
                raise
        return True

    def record_duplicate(self, order_id, source_key, execution_arn, now):
        with translate_errors():
            aws.orders_table().update_item(
                Key=header_key(order_id),
                UpdateExpression=(
                    "ADD duplicateSubmissions :one "
                    "SET lastDuplicateAt = :now, lastDuplicateSourceKey = :key, lastDuplicateExecutionArn = :arn"
                ),
                ExpressionAttributeValues={":one": 1, ":now": now, ":key": source_key, ":arn": execution_arn},
            )

    def record_notification(self, order_id, status, now, location=None, note=None):
        sets = ["notificationStatus = :s", "notifiedAt = :now", "updatedAt = :now"]
        values = {":s": status, ":now": now}
        if location:
            sets.append("notificationLocation = :loc")
            values[":loc"] = location
        if note:
            sets.append("notificationNote = :note")
            values[":note"] = note
        with translate_errors():
            aws.orders_table().update_item(
                Key=header_key(order_id),
                UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression="attribute_exists(orderId)",
                ExpressionAttributeValues=values,
            )

    def find_processed(self, start, end):
        """One Query per UTC date on the sparse index; the table is never scanned."""
        start_s, end_s = iso(start), iso(end)
        day = start.date()
        while day <= end.date():
            query = {
                "IndexName": REPORT_INDEX,
                "KeyConditionExpression": Key("processedDate").eq(day.isoformat()) & Key("processedAt").between(start_s, end_s),
            }
            while True:
                with translate_errors():
                    page = aws.orders_table().query(**query)
                # BETWEEN is inclusive; the end of the period is exclusive
                yield from (item for item in page["Items"] if item["processedAt"] < end_s)
                if "LastEvaluatedKey" not in page:
                    break
                query["ExclusiveStartKey"] = page["LastEvaluatedKey"]
            day += timedelta(days=1)
