"""register-order handler: the idempotency gate of the order workflow.

Input : output of validate-order + {"executionArn"}
Output: {"duplicate": bool, "orderId", "existingStatus"?, "samePayload"?, "originalExecutionArn"?}
"""

from order_registration_service import OrderRegistrationService

from orderlib.inputs import required_dict, required_str
from orderlib.repositories import DynamoOrderRepository

service = OrderRegistrationService(orders=DynamoOrderRepository())


def handler(event, context=None):
    return service.register(
        order_id=required_str(event, "orderId"),
        execution_arn=required_str(event, "executionArn"),
        order=required_dict(event, "order"),
        valid=event.get("valid") is True,
        errors=event.get("errors") or [],
        payload_hash=event.get("payloadHash"),
        source=event.get("source") or {},
    )
