"""Pricing rules. Pure calculation: no database, no AWS access.

* subtotal       = sum(unitPrice * quantity) using the prices quoted by check-product
* discount       = 10 % of the subtotal when the subtotal is strictly above $500
                   (the delivery charge is not part of the discount base)
* deliveryCharge = $15 for EXPRESS, $0 for STANDARD
* total          = subtotal - discount + deliveryCharge, rounded half-up to cents
"""

from dataclasses import dataclass
from decimal import Decimal

from orderlib.errors import InvalidInputError
from orderlib.inputs import amount, positive_int, required_str
from orderlib.money import money
from orderlib.util import log


@dataclass(frozen=True)
class PricingPolicy:
    discount_threshold: Decimal
    discount_rate: Decimal
    delivery_fees: dict[str, Decimal]
    currency: str = "USD"


class PricingService:
    def __init__(self, policy: PricingPolicy):
        self._policy = policy

    def price_order(self, order_id: str, delivery_type: str, items: list[dict]) -> dict:
        policy = self._policy
        if delivery_type not in policy.delivery_fees:
            raise InvalidInputError(f"Unknown deliveryType {delivery_type}")

        lines = [self._line(item) for item in items]
        subtotal = money(sum((line["lineTotal"] for line in lines), Decimal("0")))
        rate = policy.discount_rate if subtotal > policy.discount_threshold else Decimal("0")
        discount = money(subtotal * rate)
        delivery = money(policy.delivery_fees[delivery_type])
        total = money(subtotal - discount + delivery)
        log("order_priced", orderId=order_id, subtotal=subtotal, discount=discount, total=total)
        return {
            "orderId": order_id,
            "lines": lines,
            "subtotal": subtotal,
            "discountRate": rate,
            "discountAmount": discount,
            "deliveryType": delivery_type,
            "deliveryCharge": delivery,
            "totalAmount": total,
            "totalQuantity": sum(line["quantity"] for line in lines),
            "currency": policy.currency,
        }

    @staticmethod
    def _line(item):
        unit_price, quantity = money(amount(item, "unitPrice", minimum="0.01")), positive_int(item, "quantity")
        return {
            "productId": required_str(item, "productId"),
            "productName": item.get("productName"),
            "quantity": quantity,
            "unitPrice": unit_price,
            "lineTotal": money(unit_price * quantity),
        }
