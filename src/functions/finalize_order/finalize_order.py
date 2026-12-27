"""finalize-order handler: persist the final result and settle the inventory.

Input : {"orderId", "executionArn", "status": CONFIRMED|REJECTED|FAILED,
         "rejection"?: {"code","reason"}, "failure"?: {"Error","Cause"}}
Output: {"orderId", "status", "customerId", "totalAmount", "paymentId", "paymentStatus",
         "rejectionCode", "rejectionReason", "failureError", "processedAt",
         "inventoryStatus", "alreadyFinal"}
"""

from order_finalization_service import OrderFinalizationService

from orderlib.inputs import required_str
from orderlib.repositories import DynamoInventoryRepository, DynamoOrderRepository
from orderlib.util import to_jsonable

service = OrderFinalizationService(orders=DynamoOrderRepository(), inventory=DynamoInventoryRepository())


def handler(event, context=None):
    return to_jsonable(
        service.finalize(
            order_id=required_str(event, "orderId"),
            execution_arn=required_str(event, "executionArn"),
            status=required_str(event, "status"),
            rejection=event.get("rejection") or {},
            failure=event.get("failure") or {},
        )
    )
