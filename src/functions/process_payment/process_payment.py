"""process-payment handler: charge an order, or refund it as compensation.

Input (CHARGE): {"action": "CHARGE", "orderId", "amount", "currency", "paymentMethod", "paymentToken"?}
Input (REFUND): {"action": "REFUND", "orderId", "reason"?}
"""

import os

from payment_gateway import SimulatedPaymentGateway
from payment_service import PaymentService

from orderlib.errors import InvalidInputError
from orderlib.inputs import amount, required_str
from orderlib.money import money
from orderlib.repositories import DynamoOrderRepository, DynamoPaymentRepository
from orderlib.util import to_jsonable

service = PaymentService(
    orders=DynamoOrderRepository(),
    payments=DynamoPaymentRepository(),
    gateway=SimulatedPaymentGateway(temporary_failures=int(os.environ.get("TEMPORARY_FAILURES", "2"))),
)


def handler(event, context=None):
    action = required_str(event, "action")
    order_id = required_str(event, "orderId")
    if action == "CHARGE":
        result = service.charge(
            order_id=order_id,
            amount=money(amount(event, "amount", minimum="0.01")),
            currency=required_str(event, "currency"),
            method=required_str(event, "paymentMethod"),
            token=event.get("paymentToken"),
        )
    elif action == "REFUND":
        result = service.refund(order_id, reason=event.get("reason") or "Order could not be completed")
    else:
        raise InvalidInputError(f"Unknown payment action {action}")
    return to_jsonable(result)
