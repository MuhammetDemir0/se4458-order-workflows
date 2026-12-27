"""send-notification handler: tell the customer the outcome of the order (simulated e-mail).

Input : {"orderId", "customerId"?, "outcome": finalize-order output}
Output: {"orderId", "notificationStatus": SENT|SKIPPED, "channel"?, "location"?}
"""

from notification_service import NotificationService

from orderlib.inputs import required_dict, required_str
from orderlib.repositories import DynamoCustomerRepository, DynamoOrderRepository, S3NotificationOutbox

service = NotificationService(
    customers=DynamoCustomerRepository(),
    orders=DynamoOrderRepository(),
    outbox=S3NotificationOutbox(),
)


def handler(event, context=None):
    outcome = required_dict(event, "outcome")
    return service.notify(
        order_id=required_str(event, "orderId"),
        customer_id=event.get("customerId") or outcome.get("customerId"),
        outcome=outcome,
    )
