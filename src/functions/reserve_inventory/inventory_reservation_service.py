"""Inventory reservation: the stock guarantee.

The repository reserves all lines in one transaction, all or nothing. If two orders compete
for the last unit, one reservation succeeds and the other order is rejected for insufficient
stock. Stock can never become negative and an order never holds a partial reservation.

Reserving before payment means no customer is charged for stock that is gone. If payment
fails, order finalization releases the reservation (compensation).
"""

from orderlib.errors import InvalidOrderStateError, OrderConditionFailed, StockConditionFailed
from orderlib.inputs import amount, positive_int, required_list, required_str
from orderlib.ports import InventoryRepository, OrderRepository
from orderlib.util import iso, log, utc_now


class InventoryReservationService:
    def __init__(self, orders: OrderRepository, inventory: InventoryRepository):
        self._orders = orders
        self._inventory = inventory

    def reserve(self, order_id: str, execution_arn: str, pricing: dict) -> dict:
        self._check_pricing(pricing)
        try:
            self._inventory.reserve(order_id, execution_arn, pricing, iso(utc_now()))
        except StockConditionFailed as exc:
            log("inventory_reservation_failed", orderId=order_id, products=exc.product_ids)
            return {
                "orderId": order_id,
                "reserved": False,
                "reasonCode": "INSUFFICIENT_STOCK",
                "reason": f"Stock was taken by another order before reservation: {exc}",
            }
        except OrderConditionFailed as exc:
            return self._resolve_conflict(order_id, execution_arn, exc)
        log("inventory_reserved", orderId=order_id, lines=[(line["productId"], line["quantity"]) for line in pricing["lines"]])
        return {"orderId": order_id, "reserved": True}

    def _resolve_conflict(self, order_id, execution_arn, exc):
        """Either a retry of our own committed reservation, or an unexpected order state."""
        order = self._orders.get(order_id) or {}
        if order.get("executionArn") == execution_arn and order.get("inventoryStatus") in ("RESERVED", "COMMITTED"):
            log("inventory_reservation_replayed", orderId=order_id)
            return {"orderId": order_id, "reserved": True, "replayed": True}
        raise InvalidOrderStateError(f"Order {order_id} cannot be reserved in status {order.get('status', 'MISSING')}") from exc

    @staticmethod
    def _check_pricing(pricing):
        for line in required_list(pricing, "lines"):
            required_str(line, "productId")
            positive_int(line, "quantity")
            amount(line, "unitPrice", minimum="0.01")
            amount(line, "lineTotal", minimum="0.01")
        for field in ("subtotal", "totalAmount"):
            amount(pricing, field, minimum="0.01")
        for field in ("discountRate", "discountAmount", "deliveryCharge"):
            amount(pricing, field)
        positive_int(pricing, "totalQuantity")
        required_str(pricing, "currency")
