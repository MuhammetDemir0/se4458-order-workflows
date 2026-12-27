"""Customer notification.

It runs after the order is finalized. A failure here is caught by the state machine and
recorded (notificationStatus = FAILED); it never repeats payment and never changes the
order result. Delivery itself is behind the ``NotificationOutbox`` interface: today a file
in the S3 outbox, in a real system Amazon SES.
"""

import re

from orderlib.errors import InvalidInputError, NotificationDeliveryError
from orderlib.money import money
from orderlib.ports import CustomerRepository, NotificationOutbox, OrderRepository
from orderlib.util import CONFIRMED, FINAL_STATUSES, iso, log, utc_now

EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class NotificationService:
    def __init__(self, customers: CustomerRepository, orders: OrderRepository, outbox: NotificationOutbox):
        self._customers = customers
        self._orders = orders
        self._outbox = outbox

    def notify(self, order_id: str, customer_id: str | None, outcome: dict) -> dict:
        status = outcome.get("status")
        if status not in FINAL_STATUSES:
            raise InvalidInputError(f"Cannot notify about order status {status}")
        now = iso(utc_now())
        customer = self._customers.get(customer_id) if customer_id else None
        if customer is None:
            # Unknown customer (e.g. invalid order): there is nobody to notify. Not an error.
            self._orders.record_notification(order_id, "SKIPPED", now, note="No known customer to notify")
            log("notification_skipped", orderId=order_id, customerId=customer_id)
            return {"orderId": order_id, "notificationStatus": "SKIPPED"}

        email = (customer.get("email") or "").strip()
        if not EMAIL_RE.fullmatch(email):
            raise NotificationDeliveryError(f"Customer {customer_id} has no valid e-mail address on file")

        location = self._outbox.send(
            order_id,
            status,
            {
                "channel": "EMAIL",
                "to": email,
                "subject": f"Your order {order_id} " + ("is confirmed" if status == CONFIRMED else "could not be completed"),
                "body": self._body(customer.get("name") or "Customer", order_id, outcome),
                "orderId": order_id,
                "orderStatus": status,
                "createdAt": now,
            },
        )
        self._orders.record_notification(order_id, "SENT", now, location=location)
        # The address itself is personal data and stays out of the logs.
        log("notification_sent", orderId=order_id, customerId=customer_id, status=status, key=location)
        return {"orderId": order_id, "notificationStatus": "SENT", "channel": "EMAIL", "location": location}

    @staticmethod
    def _body(name, order_id, outcome):
        if outcome["status"] == CONFIRMED:
            return (
                f"Dear {name}, thank you for your order {order_id}. We charged {money(outcome['totalAmount'])} USD "
                f"(payment {outcome.get('paymentId')}). Your items will ship soon."
            )
        payment = {
            "CAPTURED": "Your payment was received and our team will return it to you.",
            "REFUNDED": "Your payment has been refunded.",
        }.get(outcome.get("paymentStatus"), "You have not been charged.")
        reason = outcome.get("rejectionReason") or "a technical problem"
        return f"Dear {name}, we could not complete your order {order_id}. Reason: {reason}. {payment}"
