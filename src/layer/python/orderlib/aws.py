"""Cached boto3 clients and table handles.

Clients are created once per Lambda execution environment (outside the handler call)
so warm invocations reuse their HTTP connections. ``reset()`` exists for unit tests.
"""

import os
from functools import cache

import boto3
from botocore.config import Config

# "standard" retry mode retries throttling and 5xx errors with exponential backoff
# before an exception ever reaches our code.
_BOTO_CONFIG = Config(retries={"max_attempts": 5, "mode": "standard"}, connect_timeout=3, read_timeout=5)


def env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Environment variable {name} is not set")
    return value


@cache
def dynamodb():
    return boto3.resource("dynamodb", config=_BOTO_CONFIG)


@cache
def s3():
    return boto3.client("s3", config=_BOTO_CONFIG)


def table(env_name: str):
    """Return the DynamoDB Table whose name is stored in environment variable ``env_name``."""
    return dynamodb().Table(env(env_name))


def ddb_client():
    """Low-level client that still accepts plain Python values (created from the resource)."""
    return dynamodb().meta.client


def orders_table():
    return table("ORDERS_TABLE")


def customers_table():
    return table("CUSTOMERS_TABLE")


def products_table():
    return table("PRODUCTS_TABLE")


def reset() -> None:
    dynamodb.cache_clear()
    s3.cache_clear()
