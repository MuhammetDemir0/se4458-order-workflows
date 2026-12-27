"""check-product handler: availability and current price of ONE order line.

The Map state runs one invocation per order item, in parallel.

Input : {"productId", "quantity"}
Output: {"productId", "productName", "quantity", "unitPrice", "availableQuantity", "available",
         "reasonCode"?, "reason"?}
"""

from product_availability_service import ProductAvailabilityService

from orderlib.inputs import positive_int, required_str
from orderlib.repositories import DynamoProductRepository
from orderlib.util import to_jsonable

service = ProductAvailabilityService(products=DynamoProductRepository())


def handler(event, context=None):
    return to_jsonable(service.check(required_str(event, "productId"), positive_int(event, "quantity")))
