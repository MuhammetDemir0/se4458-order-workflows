"""Money arithmetic with Decimal. Floats are never used for amounts."""

from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


def to_decimal(value) -> Decimal:
    """Convert a JSON number/string to Decimal without binary float artefacts."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise TypeError("bool is not a monetary amount")
    if isinstance(value, float):
        return Decimal(repr(value))
    return Decimal(str(value))


def money(value) -> Decimal:
    """Round to cents, half up (the usual commercial rounding)."""
    return to_decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)
