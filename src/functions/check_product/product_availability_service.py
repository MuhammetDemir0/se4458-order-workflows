"""Product availability and quoted price.

The unit price read here is the price quoted to the customer; it is copied into the order
item record at reservation time ("price at the time of purchase"), so later price changes
never alter this order.

This check is an early, cheap rejection. It is not the stock guarantee: two orders can both
see the last unit here. The atomic guarantee is the reservation.
"""

from orderlib.errors import InvalidCatalogDataError, InvalidInputError
from orderlib.inputs import amount
from orderlib.money import money
from orderlib.ports import ProductRepository
from orderlib.util import log


class ProductAvailabilityService:
    def __init__(self, products: ProductRepository):
        self._products = products

    def check(self, product_id: str, quantity: int) -> dict:
        product = self._products.get(product_id)
        if product is None:
            result = {
                "productId": product_id,
                "quantity": quantity,
                "available": False,
                "reasonCode": "PRODUCT_NOT_FOUND",
                "reason": f"Product {product_id} does not exist",
            }
        else:
            unit_price, in_stock = self._price_and_stock(product)
            result = {
                "productId": product_id,
                "productName": product.get("name"),
                "quantity": quantity,
                "unitPrice": unit_price,
                "availableQuantity": in_stock,
                "available": in_stock >= quantity,
            }
            if not result["available"]:
                result["reasonCode"] = "INSUFFICIENT_STOCK"
                result["reason"] = f"Product {product_id}: requested {quantity}, available {in_stock}"
        log("product_checked", **result)
        return result

    @staticmethod
    def _price_and_stock(product):
        """A broken catalogue record must stop the order, never sell a product for nothing."""
        try:
            return money(amount(product, "unitPrice", minimum="0.01")), int(amount(product, "availableQuantity"))
        except InvalidInputError as exc:
            raise InvalidCatalogDataError(f"Product {product['productId']}: {exc}") from exc
