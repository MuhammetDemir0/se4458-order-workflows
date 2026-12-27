"""Order finalization. Every terminal path of the workflow ends here.

* CONFIRMED (payment captured): the order becomes CONFIRMED and the reservation is committed
  (reserved -> sold). This is the "update inventory for successfully processed orders" step:
  the stock taken out at reservation time now stays out for good.
* REJECTED / FAILED: the final status is stored and reserved stock, if any, is given back.

Both paths are idempotent: a final order is never changed again, so a repeated call cannot
commit or release stock twice. Only the execution that registered the order may finalize it,
so a failing duplicate submission can never close somebody else's order.
"""

from orderlib.errors import (
    InvalidInputError,
    InvalidOrderStateError,
    InventoryInconsistencyError,
    OrderConditionFailed,
    StockConditionFailed,
    TransientError,
)
from orderlib.ports import InventoryRepository, OrderRepository
from orderlib.util import CONFIRMED, FINAL_STATUSES, REJECTED, iso, log, utc_now

RESULT_FIELDS = (
    "orderId",
    "status",
    "customerId",
    "totalAmount",
    "paymentId",
    "paymentStatus",
    "rejectionCode",
    "rejectionReason",
    "failureError",
    "processedAt",
    "inventoryStatus",
)


class OrderFinalizationService:
    def __init__(self, orders: OrderRepository, inventory: InventoryRepository):
        self._orders = orders
        self._inventory = inventory

    def finalize(self, order_id: str, execution_arn: str, status: str, rejection: dict, failure: dict) -> dict:
        if status not in FINAL_STATUSES:
            raise InvalidInputError(f"{status} is not a final order status")
        now = iso(utc_now())
        details = {} if status == CONFIRMED else self._details(status, rejection, failure)

        order = self._orders.get(order_id)
        if order is None:
            return self._create_final_record(order_id, execution_arn, status, details, now)
        if order.get("executionArn") != execution_arn:
            raise InvalidOrderStateError(f"Order {order_id} belongs to another execution")
        if order["status"] in FINAL_STATUSES:
            return self._already_final(order, status)

        items = self._orders.get_items(order_id)
        try:
            if status == CONFIRMED:
                self._inventory.commit(order_id, items, now)
            else:
                self._inventory.close(order, items, status, details, now)
        except StockConditionFailed as exc:
            raise InventoryInconsistencyError(f"Reserved stock does not match order {order_id}: {exc}") from exc
        except OrderConditionFailed as exc:
            order = self._orders.get(order_id)
            if order["status"] in FINAL_STATUSES:
                return self._already_final(order, status)
            raise InvalidOrderStateError(
                f"Order {order_id} cannot become {status}: status={order['status']}, "
                f"inventory={order.get('inventoryStatus')}, payment={order.get('paymentStatus')}"
            ) from exc

        order = self._orders.get(order_id)
        log("order_finalized", orderId=order_id, status=order["status"], inventoryStatus=order["inventoryStatus"])
        return self._result(order, already_final=False)

    def _create_final_record(self, order_id, execution_arn, status, details, now):
        """Registration never happened (e.g. it failed); still persist the outcome."""
        if status == CONFIRMED:
            raise InvalidOrderStateError(f"Order {order_id} does not exist and cannot be confirmed")
        order = {
            "orderId": order_id,
            "executionArn": execution_arn,
            "status": status,
            "processedAt": now,
            "processedDate": now[:10],
            "receivedAt": now,
            "updatedAt": now,
            "inventoryStatus": "NONE",
            "paymentStatus": "NONE",
            "notificationStatus": "PENDING",
            **details,
        }
        if not self._orders.create(order):
            raise TransientError(f"Order {order_id} appeared concurrently; retry")
        log("order_finalized", orderId=order_id, status=status, inventoryStatus="NONE")
        return self._result(order, already_final=False)

    @staticmethod
    def _details(status, rejection, failure):
        """Business rejections and technical failures are stored in separate fields."""
        if status == REJECTED:
            return {
                "rejectionCode": str(rejection.get("code") or "REJECTED")[:100],
                "rejectionReason": str(rejection.get("reason") or "Order rejected")[:1000],
            }
        return {
            "failureError": str(failure.get("Error") or "UnknownError")[:200],
            "failureCause": str(failure.get("Cause") or "")[:1000],
        }

    def _already_final(self, order, requested):
        log("order_already_final", orderId=order["orderId"], status=order["status"], requested=requested)
        return self._result(order, already_final=True)

    @staticmethod
    def _result(order, already_final):
        return {**{field: order.get(field) for field in RESULT_FIELDS}, "alreadyFinal": already_final}
