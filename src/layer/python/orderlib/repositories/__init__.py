"""Data access layer: the only code in the project that talks to DynamoDB and S3."""

from orderlib.repositories.catalog import DynamoCustomerRepository, DynamoProductRepository
from orderlib.repositories.files import S3NotificationOutbox, S3OrderFileStore
from orderlib.repositories.inventory import DynamoInventoryRepository
from orderlib.repositories.orders import DynamoOrderRepository
from orderlib.repositories.payments import DynamoPaymentRepository

__all__ = [
    "DynamoCustomerRepository",
    "DynamoInventoryRepository",
    "DynamoOrderRepository",
    "DynamoPaymentRepository",
    "DynamoProductRepository",
    "S3NotificationOutbox",
    "S3OrderFileStore",
]
