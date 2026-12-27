"""Input validation shared by the handlers.

Every function checks its own input, even though the state machine is the only caller:
each service has to be safe to call on its own.
"""

from decimal import Decimal, InvalidOperation

from orderlib.errors import InvalidInputError
from orderlib.money import to_decimal


def required_str(event, name: str) -> str:
    value = event.get(name) if isinstance(event, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise InvalidInputError(f"{name} is required and must be a non-empty string")
    return value


def required_dict(event, name: str) -> dict:
    value = event.get(name) if isinstance(event, dict) else None
    if not isinstance(value, dict):
        raise InvalidInputError(f"{name} is required and must be an object")
    return value


def required_list(event, name: str) -> list:
    value = event.get(name) if isinstance(event, dict) else None
    if not isinstance(value, list) or not value:
        raise InvalidInputError(f"{name} is required and must be a non-empty array")
    return value


def positive_int(event, name: str) -> int:
    value = event.get(name) if isinstance(event, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise InvalidInputError(f"{name} must be a positive integer")
    return value


def amount(event, name: str, *, minimum: str = "0") -> Decimal:
    value = event.get(name) if isinstance(event, dict) else None
    try:
        number = to_decimal(value)
    except (InvalidOperation, TypeError) as exc:
        raise InvalidInputError(f"{name} must be a number") from exc
    if not number.is_finite() or number < Decimal(minimum):
        raise InvalidInputError(f"{name} must be a number of at least {minimum}")
    return number
