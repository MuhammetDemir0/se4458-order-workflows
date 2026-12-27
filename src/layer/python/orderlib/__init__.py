"""Shared helpers for the order-processing Lambda functions.

Deployed as a Lambda layer (``python/orderlib``) so every function uses the same
error types, money arithmetic, time format and DynamoDB access code. The layer holds
no business rules: each rule lives in exactly one function.
"""
