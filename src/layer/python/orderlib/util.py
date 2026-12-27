"""Time format, JSON conversion and structured logging."""

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal

# Order statuses. FINAL statuses carry processedAt/processedDate (the report index keys).
RECEIVED = "RECEIVED"
PENDING_PAYMENT = "PENDING_PAYMENT"
CONFIRMED = "CONFIRMED"
REJECTED = "REJECTED"
FAILED = "FAILED"
FINAL_STATUSES = (CONFIRMED, REJECTED, FAILED)

ORDER_SK = "ORDER"
PAYMENT_SK = "PAYMENT"
ITEM_SK_PREFIX = "ITEM#"


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    """Fixed-width UTC timestamp, e.g. 2026-12-17T13:05:09.123456Z.

    Fixed width matters: the report index sorts processedAt as a string, so every value
    must have the same format for lexicographic order to equal chronological order.
    """
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"Timestamp without a time zone: {value}")
    return parsed.astimezone(UTC)


def to_jsonable(value):
    """Convert DynamoDB Decimals (recursively) into int/float so Lambda can return JSON."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(v) for v in value]
    return value


def canonical_hash(value) -> str:
    """SHA-256 of a canonical JSON encoding (sorted keys, no whitespace)."""
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def log(event: str, **fields) -> None:
    """One JSON object per line, so CloudWatch Logs Insights can filter on any field."""
    print(json.dumps({"event": event, **to_jsonable(fields)}, default=str))
