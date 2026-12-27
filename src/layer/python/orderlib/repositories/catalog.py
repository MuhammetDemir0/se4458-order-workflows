"""Customers and products (read side)."""

from orderlib import aws
from orderlib.repositories._dynamo import translate_errors


class DynamoCustomerRepository:
    def get(self, customer_id):
        with translate_errors():
            return aws.customers_table().get_item(Key={"customerId": customer_id}, ConsistentRead=True).get("Item")


class DynamoProductRepository:
    def get(self, product_id):
        with translate_errors():
            return aws.products_table().get_item(Key={"productId": product_id}, ConsistentRead=True).get("Item")
