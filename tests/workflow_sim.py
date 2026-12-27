"""A small Python mirror of statemachines/order-processing.asl.json.

It calls the real Lambda handlers in the same order and with the same payloads as the
state machine (including the payment Retry/Catch rules), against moto. This lets the
mandatory test scenarios run as fast unit tests; the same scenarios are run on AWS by
scripts/run_scenarios.py.
"""

import json

import boto3
import calculate_total
import check_customer
import check_product
import finalize_order
import process_payment
import register_order
import reserve_inventory
import send_notification
import validate_order

from conftest import ENV
from orderlib.errors import PaymentDeclinedError, PaymentGatewayTemporaryError

PAYMENT_MAX_ATTEMPTS = 4  # 1 + Retry MaxAttempts 3


def upload(key, body):
    data = body if isinstance(body, (bytes, str)) else json.dumps(body)
    boto3.client("s3", region_name="eu-central-1").put_object(Bucket=ENV["ORDER_BUCKET"], Key=key, Body=data)
    return {"detail": {"bucket": {"name": ENV["ORDER_BUCKET"]}, "object": {"key": key, "etag": "etag-" + key}}}


def run(event, execution="arn:exec:1"):
    """Return (terminal_state, details) like the state machine would end."""
    detail = event["detail"]
    validation = validate_order.handler(
        {"bucket": detail["bucket"]["name"], "key": detail["object"]["key"], "eTag": detail["object"]["etag"]}
    )
    order_id, order = validation["orderId"], validation["order"]
    registration = register_order.handler({**validation, "executionArn": execution})
    if registration["duplicate"]:
        return "DuplicateOrderIgnored", {"registration": registration}

    rejection = None
    if not validation["valid"]:
        rejection = {"code": "INVALID_ORDER", "reason": "; ".join(validation["errors"])}
    else:
        customer = check_customer.handler({"customerId": order["customerId"]})
        stock = [check_product.handler(item) for item in order["items"]]  # Map state
        unavailable = [s for s in stock if not s["available"]]
        if not customer["eligible"]:
            rejection = {"code": customer["reasonCode"], "reason": customer["reason"]}
        elif unavailable:
            code = "PRODUCT_NOT_FOUND" if any(s["reasonCode"] == "PRODUCT_NOT_FOUND" for s in unavailable) else "INSUFFICIENT_STOCK"
            rejection = {"code": code, "reason": "; ".join(s["reason"] for s in unavailable)}

    if rejection is None:
        pricing = calculate_total.handler({"orderId": order_id, "deliveryType": order["deliveryType"], "items": stock})
        reservation = reserve_inventory.handler({"orderId": order_id, "executionArn": execution, "pricing": pricing})
        if not reservation["reserved"]:
            rejection = {"code": reservation["reasonCode"], "reason": reservation["reason"]}

    payment = None
    if rejection is None:
        payload = {
            "action": "CHARGE",
            "orderId": order_id,
            "amount": pricing["totalAmount"],
            "currency": pricing["currency"],
            "paymentMethod": order["paymentMethod"],
        }
        if order.get("paymentToken"):
            payload["paymentToken"] = order["paymentToken"]
        for attempt in range(1, PAYMENT_MAX_ATTEMPTS + 1):
            try:
                payment = process_payment.handler(payload)
                break
            except PaymentGatewayTemporaryError:
                if attempt == PAYMENT_MAX_ATTEMPTS:
                    rejection = {"code": "PAYMENT_UNAVAILABLE", "reason": "Payment provider was still unavailable after 4 attempts"}
            except PaymentDeclinedError:
                rejection = {"code": "PAYMENT_DECLINED", "reason": "Payment was declined by the payment provider"}
                break

    if rejection is None:
        outcome = finalize_order.handler({"orderId": order_id, "executionArn": execution, "status": "CONFIRMED"})
    else:
        outcome = finalize_order.handler({"orderId": order_id, "executionArn": execution, "status": "REJECTED", "rejection": rejection})

    try:
        notification = send_notification.handler({"orderId": order_id, "customerId": order.get("customerId"), "outcome": outcome})
    except Exception as exc:  # Catch -> RecordNotificationFailure
        notification = {"notificationStatus": "FAILED", "error": type(exc).__name__}
        boto3.resource("dynamodb", region_name="eu-central-1").Table(ENV["ORDERS_TABLE"]).update_item(
            Key={"orderId": order_id, "sk": "ORDER"},
            UpdateExpression="SET notificationStatus = :f, notificationError = :e",
            ExpressionAttributeValues={":f": "FAILED", ":e": type(exc).__name__},
        )

    state = "OrderConfirmed" if outcome["status"] == "CONFIRMED" else "OrderRejected"
    return state, {"outcome": outcome, "payment": payment, "notification": notification, "rejection": rejection}
