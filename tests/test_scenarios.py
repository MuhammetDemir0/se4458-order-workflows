"""The mandatory test scenarios (T1-T14) run against moto through workflow_sim.

The same files from test-data/orders are uploaded to the real bucket on AWS by
scripts/run_scenarios.py; these tests prove the Lambda logic before deployment.
"""

import json
from datetime import UTC
from decimal import Decimal
from pathlib import Path

import workflow_sim as wf
from conftest import ENV, order_item, product

ORDERS = Path(__file__).resolve().parent.parent / "test-data" / "orders"


def load(name):
    return json.loads((ORDERS / name).read_text(encoding="utf-8"))


def submit(name, key=None, execution=None):
    key = key or f"incoming/{name}"
    body = (ORDERS / name).read_bytes()
    return wf.run(wf.upload(key, body), execution=execution or f"exec-{key}")


def test_t01_valid_order_confirmed_and_persisted(aws):
    state, d = submit("T01-valid-order.json")
    assert state == "OrderConfirmed"
    header = order_item(aws, "ORD-1001")
    assert header["status"] == "CONFIRMED" and header["totalAmount"] == Decimal("154.90")
    assert header["deliveryCharge"] == Decimal("15") and header["discountAmount"] == Decimal("0")
    assert header["notificationStatus"] == "SENT"


def test_t02_invalid_order_rejected(aws):
    state, d = submit("T02-invalid-order.json")
    assert state == "OrderRejected"
    header = order_item(aws, "ORD-2001")
    assert header["status"] == "REJECTED" and header["rejectionCode"] == "INVALID_ORDER"
    assert "deliveryType" in header["rejectionReason"]


def test_t02b_malformed_file_rejected_under_surrogate_id(aws):
    state, d = submit("T02b-malformed.json")
    assert state == "OrderRejected"
    assert d["outcome"]["orderId"].startswith("UNIDENTIFIED-")
    assert d["notification"]["notificationStatus"] == "SKIPPED"


def test_t03_insufficient_stock_rejected(aws):
    state, d = submit("T03-insufficient-stock.json")
    assert state == "OrderRejected"
    assert order_item(aws, "ORD-3001")["rejectionCode"] == "INSUFFICIENT_STOCK"
    assert product(aws, "P300")["availableQuantity"] == 50 and product(aws, "P100")["availableQuantity"] == 500


def test_t04_blocked_customer_rejected(aws):
    state, d = submit("T04-blocked-customer.json")
    assert state == "OrderRejected"
    assert order_item(aws, "ORD-4001")["rejectionCode"] == "CUSTOMER_BLOCKED"
    assert order_item(aws, "ORD-4001", "PAYMENT") is None  # never charged


def test_t05_multiple_products_all_items_processed(aws):
    state, d = submit("T05-multiple-products.json")
    assert state == "OrderConfirmed"
    header = order_item(aws, "ORD-5001")
    assert header["subtotal"] == Decimal("1028.98")
    assert header["discountAmount"] == Decimal("102.90")
    assert header["totalAmount"] == Decimal("926.08")
    for pid, qty, price in [("P300", 2, "349.99"), ("P500", 1, "279.00"), ("P100", 2, "25.00")]:
        item = order_item(aws, "ORD-5001", f"ITEM#{pid}")
        assert item["quantity"] == qty and item["unitPrice"] == Decimal(price)
    assert product(aws, "P300")["availableQuantity"] == 48


def test_t06_temporary_payment_failure_recovers(aws):
    state, d = submit("T06-temporary-payment-failure.json")
    assert state == "OrderConfirmed"
    payment = order_item(aws, "ORD-6001", "PAYMENT")
    assert payment["status"] == "CAPTURED" and payment["attempts"] == 3


def test_t07_permanent_payment_failure_rejected_and_stock_released(aws):
    state, d = submit("T07-permanent-payment-failure.json")
    assert state == "OrderRejected"
    header = order_item(aws, "ORD-7001")
    assert header["rejectionCode"] == "PAYMENT_DECLINED" and header["inventoryStatus"] == "RELEASED"
    p = product(aws, "P500")
    assert (p["availableQuantity"], p["reservedQuantity"]) == (30, 0)
    assert order_item(aws, "ORD-7001", "PAYMENT")["attempts"] == 1  # declines are not retried


def test_t08_duplicate_submission_charges_and_deducts_once(aws):
    submit("T01-valid-order.json")
    before = product(aws, "P100")["availableQuantity"]
    state_same_key, _ = submit("T01-valid-order.json", execution="exec-again")  # same file uploaded again
    state_new_key, d = submit("T08-duplicate-submission.json")  # same orderId, different file
    assert state_same_key == state_new_key == "DuplicateOrderIgnored"
    assert d["registration"]["existingStatus"] == "CONFIRMED" and d["registration"]["samePayload"] is True
    assert product(aws, "P100")["availableQuantity"] == before == 498
    assert order_item(aws, "ORD-1001", "PAYMENT")["attempts"] == 1
    assert order_item(aws, "ORD-1001")["duplicateSubmissions"] == 2


def test_t09_inventory_updated_correctly(aws):
    state, _ = submit("T09-inventory-update.json")
    assert state == "OrderConfirmed"
    p = product(aws, "P400")
    assert (p["availableQuantity"], p["reservedQuantity"], p["soldQuantity"]) == (97, 0, 3)


def test_t10_price_change_does_not_alter_completed_order(aws):
    submit("T09-inventory-update.json")
    aws.Table(ENV["PRODUCTS_TABLE"]).update_item(
        Key={"productId": "P400"}, UpdateExpression="SET unitPrice = :p", ExpressionAttributeValues={":p": Decimal("59.99")}
    )
    state, _ = submit("T10-order-after-price-change.json")
    assert state == "OrderConfirmed"
    assert order_item(aws, "ORD-9001")["totalAmount"] == Decimal("136.50")
    assert order_item(aws, "ORD-9001", "ITEM#P400")["unitPrice"] == Decimal("45.50")
    assert order_item(aws, "ORD-10001", "ITEM#P400")["unitPrice"] == Decimal("59.99")


def test_t11_report_after_scenarios(aws, fn):
    submit("T01-valid-order.json")
    submit("T04-blocked-customer.json")
    submit("T05-multiple-products.json")
    from datetime import datetime, timedelta

    later = (datetime.now(UTC) + timedelta(minutes=1)).isoformat()
    summary = fn("aggregate_orders").handler({"scheduledTime": later, "periodMinutes": 10})["report"]["summary"]
    assert (summary["totalProcessedOrders"], summary["successfulOrders"], summary["rejectedOrders"]) == (3, 2, 1)
    assert summary["totalRevenue"] == 1080.98  # 154.90 + 926.08


def test_t12_notification_failure_does_not_repeat_payment(aws):
    state, d = submit("T12-notification-failure.json")
    assert state == "OrderConfirmed"
    header = order_item(aws, "ORD-12001")
    assert header["status"] == "CONFIRMED" and header["notificationStatus"] == "FAILED"
    assert order_item(aws, "ORD-12001", "PAYMENT")["attempts"] == 1


def test_t13_last_unit_sold_only_once(aws):
    # Both orders pass the availability check before either reserves (worst case).
    import calculate_total
    import check_product
    import register_order
    import reserve_inventory

    results = {}
    priced = {}
    for name in ("T13a-last-unit.json", "T13b-last-unit.json"):
        order = load(name)
        register_order.handler({"orderId": order["orderId"], "valid": True, "order": order, "executionArn": order["orderId"]})
        stock = [check_product.handler(i) for i in order["items"]]
        assert stock[0]["available"] is True
        priced[order["orderId"]] = calculate_total.handler({"orderId": order["orderId"], "deliveryType": "STANDARD", "items": stock})
    for order_id, pricing in priced.items():
        results[order_id] = reserve_inventory.handler({"orderId": order_id, "executionArn": order_id, "pricing": pricing})["reserved"]
    assert sorted(results.values()) == [False, True]
    assert product(aws, "P600")["availableQuantity"] == 0  # never negative


def test_t14_payment_gateway_down_retries_exhausted(aws):
    state, d = submit("T14-payment-gateway-down.json")
    assert state == "OrderRejected"
    assert order_item(aws, "ORD-14001")["rejectionCode"] == "PAYMENT_UNAVAILABLE"
    assert order_item(aws, "ORD-14001", "PAYMENT")["attempts"] == 4
    assert product(aws, "P200")["availableQuantity"] == 200
