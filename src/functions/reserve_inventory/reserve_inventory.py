"""reserve-inventory handler: reserve stock for every line and persist the priced order.

Input : {"orderId", "executionArn", "pricing": calculate-total output}
Output: {"orderId", "reserved": bool, "reasonCode"?, "reason"?, "replayed"?}
"""

from inventory_reservation_service import InventoryReservationService

from orderlib.inputs import required_dict, required_str
from orderlib.repositories import DynamoInventoryRepository, DynamoOrderRepository

service = InventoryReservationService(orders=DynamoOrderRepository(), inventory=DynamoInventoryRepository())


def handler(event, context=None):
    return service.reserve(
        order_id=required_str(event, "orderId"),
        execution_arn=required_str(event, "executionArn"),
        pricing=required_dict(event, "pricing"),
    )
