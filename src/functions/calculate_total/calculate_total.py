"""calculate-total handler: price the order.

Input : {"orderId", "deliveryType", "items": [check-product results]}
Output: {"orderId", "lines", "subtotal", "discountRate", "discountAmount", "deliveryType",
         "deliveryCharge", "totalAmount", "totalQuantity", "currency"}
"""

import os

from pricing_service import PricingPolicy, PricingService

from orderlib.inputs import required_list, required_str
from orderlib.money import to_decimal
from orderlib.util import to_jsonable

service = PricingService(
    PricingPolicy(
        discount_threshold=to_decimal(os.environ.get("DISCOUNT_THRESHOLD", "500")),
        discount_rate=to_decimal(os.environ.get("DISCOUNT_RATE", "0.10")),
        delivery_fees={
            "EXPRESS": to_decimal(os.environ.get("EXPRESS_DELIVERY_FEE", "15")),
            "STANDARD": to_decimal(os.environ.get("STANDARD_DELIVERY_FEE", "0")),
        },
    )
)


def handler(event, context=None):
    return to_jsonable(
        service.price_order(required_str(event, "orderId"), required_str(event, "deliveryType"), required_list(event, "items"))
    )
