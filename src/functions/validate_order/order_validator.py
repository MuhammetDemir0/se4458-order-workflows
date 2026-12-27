"""Structural rules of an order file. Pure functions: no AWS access, no side effects.

Only values that passed their rule are copied into the normalised order. A malformed value
is reported as an error and never travels further into the workflow or the database.
"""

import json
import re

MAX_FILE_BYTES = 64 * 1024  # an order is ~1 KB; this keeps the state payload far below 256 KB
MAX_ITEMS = 25  # one reservation transaction holds 1 + 2*items actions (DynamoDB limit: 100)
MAX_QUANTITY = 100  # per line; larger quantities are B2B orders handled elsewhere
MAX_TOKEN_LENGTH = 64

ORDER_ID_RE = re.compile(r"ORD-[A-Za-z0-9-]{1,32}")
CUSTOMER_ID_RE = re.compile(r"CUST-[A-Za-z0-9-]{1,32}")
PRODUCT_ID_RE = re.compile(r"P[A-Za-z0-9-]{1,32}")
TOKEN_RE = re.compile(rf"[A-Za-z0-9_-]{{1,{MAX_TOKEN_LENGTH}}}")
PAYMENT_METHODS = {"CREDIT_CARD", "DEBIT_CARD", "PAYPAL"}
DELIVERY_TYPES = {"STANDARD", "EXPRESS"}


def parse_and_validate(raw: bytes) -> tuple[dict, list[str]]:
    """Return (normalised_order, errors)."""
    if len(raw) > MAX_FILE_BYTES:
        return {}, [f"Order file is larger than {MAX_FILE_BYTES} bytes"]
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError) as exc:  # bad encoding, bad JSON, absurd numbers or nesting
        return {}, [f"Order file is not valid UTF-8 JSON: {type(exc).__name__}"]
    if not isinstance(data, dict):
        return {}, ["Order must be a JSON object"]

    errors: list[str] = []
    order = {
        "orderId": _identifier(data, "orderId", ORDER_ID_RE, "ORD-<letters/digits>", errors),
        "customerId": _identifier(data, "customerId", CUSTOMER_ID_RE, "CUST-<letters/digits>", errors),
        "items": _items(data.get("items"), errors),
        "paymentMethod": _choice(data, "paymentMethod", PAYMENT_METHODS, errors),
        "deliveryType": _choice(data, "deliveryType", DELIVERY_TYPES, errors),
        "paymentToken": _payment_token(data.get("paymentToken"), errors),
    }
    # Prices, totals or discounts sent by the client are ignored on purpose: all amounts
    # are calculated from the database.
    return {k: v for k, v in order.items() if v is not None}, errors


def _identifier(data, field, pattern, example, errors):
    value = _clean(data.get(field))
    if value is None:
        errors.append(f"{field} is required")
    elif not pattern.fullmatch(value):
        errors.append(f"{field} must look like {example} (letters, digits and '-', max 32 after the prefix)")
    else:
        return value
    return None


def _choice(data, field, allowed, errors):
    value = _clean(data.get(field))
    if value and value.upper() in allowed:
        return value.upper()
    errors.append(f"{field} must be one of {sorted(allowed)}")
    return None


def _payment_token(value, errors):
    """Optional token of the simulated payment provider, like a card token in reality."""
    if value is None:
        return None
    token = _clean(value)
    if token and TOKEN_RE.fullmatch(token):
        return token
    errors.append(f"paymentToken must be 1-{MAX_TOKEN_LENGTH} letters, digits, '_' or '-'")
    return None


def _items(items, errors) -> list[dict]:
    if not isinstance(items, list) or not items:
        errors.append("items must be a non-empty array")
        return []
    if len(items) > MAX_ITEMS:
        errors.append(f"an order may contain at most {MAX_ITEMS} different products")
        return []

    normalised, seen = [], set()
    for index, item in enumerate(items):
        where = f"items[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} must be an object")
            continue
        errors_before = len(errors)
        product_id, quantity = _clean(item.get("productId")), item.get("quantity")
        if product_id is None or not PRODUCT_ID_RE.fullmatch(product_id):
            errors.append(f"{where}.productId is missing or malformed")
        elif product_id in seen:
            errors.append(f"{where}.productId {product_id} appears more than once")
        else:
            seen.add(product_id)
        # bool is a subclass of int in Python, so it is excluded explicitly
        if isinstance(quantity, bool) or not isinstance(quantity, int):
            errors.append(f"{where}.quantity must be an integer")
        elif not 1 <= quantity <= MAX_QUANTITY:
            errors.append(f"{where}.quantity must be between 1 and {MAX_QUANTITY}")
        if len(errors) == errors_before:
            normalised.append({"productId": product_id, "quantity": quantity})
    return normalised


def _clean(value):
    return value.strip() or None if isinstance(value, str) else None
