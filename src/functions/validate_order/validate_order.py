"""validate-order handler: read the uploaded order file and validate its structure.

Input  (from the state machine): {"bucket", "key", "eTag"}
Output: {"valid", "orderId", "order", "errors", "payloadHash", "source"}
"""

from order_intake_service import OrderIntakeService

from orderlib.inputs import required_str
from orderlib.repositories import S3OrderFileStore

service = OrderIntakeService(files=S3OrderFileStore())


def handler(event, context=None):
    return service.read_order(
        bucket=required_str(event, "bucket"),
        key=required_str(event, "key"),
        etag=event.get("eTag") or "",
    )
