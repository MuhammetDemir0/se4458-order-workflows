"""Unit tests for each Lambda function's own responsibility."""

import json
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from conftest import ENV, order_item, product

SAMPLE = {
    "orderId": "ORD-1001",
    "customerId": "CUST-101",
    "items": [{"productId": "P100", "quantity": 2}, {"productId": "P200", "quantity": 1}],
    "paymentMethod": "CREDIT_CARD",
    "deliveryType": "EXPRESS",
}


# ---------------------------------------------------------------- validate-order ------
def test_valid_sample_order_is_normalised(fn):
    order, errors = fn("order_validator").parse_and_validate(json.dumps(SAMPLE).encode())
    assert errors == []
    assert order == SAMPLE


def test_lowercase_enums_are_normalised_and_client_prices_ignored(fn):
    data = {**SAMPLE, "paymentMethod": "credit_card", "deliveryType": "express", "totalAmount": 1, "discount": 99}
    order, errors = fn("order_validator").parse_and_validate(json.dumps(data).encode())
    assert errors == []
    assert order["paymentMethod"] == "CREDIT_CARD" and order["deliveryType"] == "EXPRESS"
    assert "totalAmount" not in order and "discount" not in order


@pytest.mark.parametrize(
    "change, expected",
    [
        ({"orderId": None}, "orderId is required"),
        ({"orderId": "1001"}, "orderId must look like"),
        ({"customerId": ""}, "customerId is required"),
        ({"items": []}, "items must be a non-empty array"),
        ({"items": [{"productId": "P100", "quantity": 0}]}, "between 1 and 100"),
        ({"items": [{"productId": "P100", "quantity": 1.5}]}, "must be an integer"),
        ({"items": [{"productId": "P100", "quantity": True}]}, "must be an integer"),
        ({"items": [{"productId": "P100", "quantity": 1}, {"productId": "P100", "quantity": 2}]}, "appears more than once"),
        ({"paymentMethod": "CASH"}, "paymentMethod must be one of"),
        ({"deliveryType": "DRONE"}, "deliveryType must be one of"),
        ({"paymentToken": ""}, "paymentToken must be"),
    ],
)
def test_invalid_orders_are_reported(fn, change, expected):
    data = {**SAMPLE, **change}
    _, errors = fn("order_validator").parse_and_validate(json.dumps(data).encode())
    assert any(expected in e for e in errors), errors


def test_malformed_json_and_non_object(fn):
    v = fn("order_validator")
    assert "not valid UTF-8 JSON" in v.parse_and_validate(b"{broken")[1][0]
    assert v.parse_and_validate(b"[1,2]")[1] == ["Order must be a JSON object"]
    assert "larger than" in v.parse_and_validate(b"x" * (v.MAX_FILE_BYTES + 1))[1][0]


def test_handler_reads_s3_and_builds_surrogate_id_for_unidentifiable_order(aws, fn):
    import boto3

    s3 = boto3.client("s3", region_name="eu-central-1")
    s3.put_object(Bucket=ENV["ORDER_BUCKET"], Key="incoming/bad.json", Body=b"not json")
    event = {"bucket": ENV["ORDER_BUCKET"], "key": "incoming/bad.json", "eTag": "abc"}
    first = fn("validate_order").handler(event)
    second = fn("validate_order").handler(event)
    assert first["valid"] is False
    assert first["orderId"].startswith("UNIDENTIFIED-")
    assert first["orderId"] == second["orderId"]  # deterministic -> redelivery is a duplicate


def test_handler_missing_object_raises_not_found(aws, fn):
    from orderlib.errors import OrderFileNotFoundError

    with pytest.raises(OrderFileNotFoundError):
        fn("validate_order").handler({"bucket": ENV["ORDER_BUCKET"], "key": "incoming/missing.json"})


# ---------------------------------------------------------------- register-order ------
def _registration(order_id="ORD-1001", execution="exec-1", payload_hash="h1"):
    return {
        "orderId": order_id,
        "valid": True,
        "order": SAMPLE,
        "payloadHash": payload_hash,
        "source": {"bucket": "b", "key": "incoming/x.json"},
        "executionArn": execution,
    }


def test_register_once_then_duplicate(aws, fn):
    reg = fn("register_order")
    assert reg.handler(_registration())["duplicate"] is False
    dup = reg.handler(_registration(execution="exec-2"))
    assert dup["duplicate"] is True and dup["samePayload"] is True and dup["existingStatus"] == "RECEIVED"
    changed = reg.handler(_registration(execution="exec-3", payload_hash="other"))
    assert changed["duplicate"] is True and changed["samePayload"] is False
    assert order_item(aws, "ORD-1001")["duplicateSubmissions"] == 2


def test_register_retry_of_same_execution_is_not_a_duplicate(aws, fn):
    reg = fn("register_order")
    reg.handler(_registration())
    again = reg.handler(_registration())
    assert again == {"duplicate": False, "orderId": "ORD-1001", "replayed": True}
    assert order_item(aws, "ORD-1001")["duplicateSubmissions"] == 0


# ---------------------------------------------------------------- checks --------------
def test_customer_eligibility(aws, fn):
    check = fn("check_customer").handler
    assert check({"customerId": "CUST-101"})["eligible"] is True
    blocked = check({"customerId": "CUST-103"})
    assert blocked["eligible"] is False and blocked["reasonCode"] == "CUSTOMER_BLOCKED"
    assert check({"customerId": "CUST-999"})["reasonCode"] == "CUSTOMER_NOT_FOUND"


def test_product_availability_and_price_from_database(aws, fn):
    check = fn("check_product").handler
    ok = check({"productId": "P200", "quantity": 1})
    assert ok["available"] is True and ok["unitPrice"] == 89.9 and ok["productName"] == "Mechanical Keyboard"
    assert check({"productId": "P700", "quantity": 1})["reasonCode"] == "INSUFFICIENT_STOCK"
    assert check({"productId": "P300", "quantity": 51})["available"] is False
    assert check({"productId": "P999", "quantity": 1})["reasonCode"] == "PRODUCT_NOT_FOUND"


# ---------------------------------------------------------------- calculate-total -----
def _line(pid, price, qty):
    return {"productId": pid, "productName": pid, "unitPrice": price, "quantity": qty}


def test_sample_order_total(fn):
    result = fn("calculate_total").handler(
        {"orderId": "ORD-1001", "deliveryType": "EXPRESS", "items": [_line("P100", 25.0, 2), _line("P200", 89.9, 1)]}
    )
    assert result["subtotal"] == 139.9
    assert result["discountAmount"] == 0
    assert result["deliveryCharge"] == 15
    assert result["totalAmount"] == 154.9


@pytest.mark.parametrize(
    "price, delivery, discount, total",
    [
        (500.00, "STANDARD", 0, 500.00),  # exactly 500 is not "above 500"
        (500.01, "STANDARD", 50.00, 450.01),  # 50.001 rounds half-up to 50.00
        (1028.98, "STANDARD", 102.90, 926.08),
        (600.00, "EXPRESS", 60.00, 555.00),  # discount on products only, delivery added after
    ],
)
def test_discount_threshold_and_rounding(fn, price, delivery, discount, total):
    result = fn("calculate_total").handler({"orderId": "ORD-1", "deliveryType": delivery, "items": [_line("P1", price, 1)]})
    assert result["discountAmount"] == discount
    assert result["totalAmount"] == total


# ---------------------------------------------------------------- reserve-inventory ---
def _prepare_order(fn, order_id, lines, execution="exec-1"):
    fn("register_order").handler({**_registration(order_id=order_id, execution=execution)})
    items = [fn("check_product").handler({"productId": p, "quantity": q}) for p, q in lines]
    pricing = fn("calculate_total").handler({"orderId": order_id, "deliveryType": "STANDARD", "items": items})
    return pricing


def test_reservation_is_atomic_across_items(aws, fn):
    pricing = _prepare_order(fn, "ORD-A", [("P100", 2), ("P600", 1)])
    # Someone else buys the last P600 between check and reservation
    aws.Table(ENV["PRODUCTS_TABLE"]).update_item(
        Key={"productId": "P600"}, UpdateExpression="SET availableQuantity = :z", ExpressionAttributeValues={":z": 0}
    )
    result = fn("reserve_inventory").handler({"orderId": "ORD-A", "executionArn": "exec-1", "pricing": pricing})
    assert result["reserved"] is False and result["reasonCode"] == "INSUFFICIENT_STOCK"
    assert "P600" in result["reason"]
    assert product(aws, "P100")["availableQuantity"] == 500  # P100 untouched: all or nothing
    assert order_item(aws, "ORD-A", "ITEM#P100") is None


def test_reservation_success_and_idempotent_replay(aws, fn):
    pricing = _prepare_order(fn, "ORD-B", [("P400", 3)])
    reserve = fn("reserve_inventory").handler
    assert reserve({"orderId": "ORD-B", "executionArn": "exec-1", "pricing": pricing})["reserved"] is True
    replay = reserve({"orderId": "ORD-B", "executionArn": "exec-1", "pricing": pricing})
    assert replay["reserved"] is True and replay["replayed"] is True
    p = product(aws, "P400")
    assert (p["availableQuantity"], p["reservedQuantity"]) == (97, 3)  # deducted once only
    item = order_item(aws, "ORD-B", "ITEM#P400")
    assert item["unitPrice"] == Decimal("45.50") and item["quantity"] == 3
    assert order_item(aws, "ORD-B")["status"] == "PENDING_PAYMENT"


# ---------------------------------------------------------------- process-payment -----
CHARGE = {"action": "CHARGE", "orderId": "ORD-P", "amount": 89.9, "currency": "USD", "paymentMethod": "CREDIT_CARD"}


def _pending_order(fn, order_id="ORD-P"):
    pricing = _prepare_order(fn, order_id, [("P200", 1)])
    fn("reserve_inventory").handler({"orderId": order_id, "executionArn": "exec-1", "pricing": pricing})
    return pricing


def test_payment_capture_is_idempotent(aws, fn):
    _pending_order(fn)
    pay = fn("process_payment").handler
    first = pay(CHARGE)
    second = pay(CHARGE)
    assert first["status"] == "CAPTURED" and second["replayed"] is True
    assert first["paymentId"] == second["paymentId"]
    assert order_item(aws, "ORD-P", "PAYMENT")["attempts"] == 1


def test_payment_refuses_a_different_amount(aws, fn):
    from orderlib.errors import InvalidOrderStateError

    _pending_order(fn)
    pay = fn("process_payment").handler
    pay(CHARGE)
    with pytest.raises(InvalidOrderStateError):
        pay({**CHARGE, "amount": 10})


def test_temporary_failures_then_success(aws, fn):
    from orderlib.errors import PaymentGatewayTemporaryError

    _pending_order(fn)
    pay = fn("process_payment").handler
    event = {**CHARGE, "paymentToken": "tok_temporary_failure"}
    for _ in range(2):
        with pytest.raises(PaymentGatewayTemporaryError):
            pay(event)
    result = pay(event)
    assert result["status"] == "CAPTURED" and result["attempts"] == 3


def test_declined_payment_is_permanent(aws, fn):
    from orderlib.errors import PaymentDeclinedError

    _pending_order(fn)
    pay = fn("process_payment").handler
    for _ in range(2):  # a repeated call stays declined, it never captures later
        with pytest.raises(PaymentDeclinedError):
            pay({**CHARGE, "paymentToken": "tok_declined"})
    assert order_item(aws, "ORD-P", "PAYMENT")["status"] == "DECLINED"
    assert order_item(aws, "ORD-P")["paymentStatus"] == "DECLINED"


def test_refund_compensation_rules(aws, fn):
    _pending_order(fn)
    pay = fn("process_payment").handler
    assert pay({"action": "REFUND", "orderId": "ORD-P"})["reason"] == "NOTHING_TO_REFUND"
    pay(CHARGE)
    assert pay({"action": "REFUND", "orderId": "ORD-P"})["refunded"] is True
    assert pay({"action": "REFUND", "orderId": "ORD-P"})["replayed"] is True
    assert order_item(aws, "ORD-P")["paymentStatus"] == "REFUNDED"


def test_refund_never_touches_a_confirmed_order(aws, fn):
    _pending_order(fn)
    fn("process_payment").handler(CHARGE)
    fn("finalize_order").handler({"orderId": "ORD-P", "executionArn": "exec-1", "status": "CONFIRMED"})
    result = fn("process_payment").handler({"action": "REFUND", "orderId": "ORD-P"})
    assert result == {"orderId": "ORD-P", "refunded": False, "reason": "ORDER_ALREADY_CONFIRMED"}


# ---------------------------------------------------------------- finalize-order ------
def test_confirm_commits_inventory_once(aws, fn):
    _pending_order(fn)
    fn("process_payment").handler(CHARGE)
    finalize = fn("finalize_order").handler
    result = finalize({"orderId": "ORD-P", "executionArn": "exec-1", "status": "CONFIRMED"})
    assert result["status"] == "CONFIRMED" and result["inventoryStatus"] == "COMMITTED"
    again = finalize({"orderId": "ORD-P", "executionArn": "exec-1", "status": "CONFIRMED"})
    assert again["alreadyFinal"] is True
    late_failure = finalize({"orderId": "ORD-P", "executionArn": "exec-1", "status": "FAILED", "failure": {"Error": "X"}})
    assert late_failure["status"] == "CONFIRMED"  # a final order never changes
    p = product(aws, "P200")
    assert (p["availableQuantity"], p["reservedQuantity"], p["soldQuantity"]) == (199, 0, 1)
    header = order_item(aws, "ORD-P")
    assert header["processedDate"] == header["processedAt"][:10]


def test_confirm_requires_captured_payment(aws, fn):
    from orderlib.errors import InvalidOrderStateError

    _pending_order(fn)
    with pytest.raises(InvalidOrderStateError):
        fn("finalize_order").handler({"orderId": "ORD-P", "executionArn": "exec-1", "status": "CONFIRMED"})


def test_reject_releases_reserved_stock(aws, fn):
    _pending_order(fn)
    assert product(aws, "P200")["availableQuantity"] == 199
    result = fn("finalize_order").handler(
        {
            "orderId": "ORD-P",
            "executionArn": "exec-1",
            "status": "REJECTED",
            "rejection": {"code": "PAYMENT_DECLINED", "reason": "declined"},
        }
    )
    assert result["status"] == "REJECTED" and result["inventoryStatus"] == "RELEASED"
    p = product(aws, "P200")
    assert (p["availableQuantity"], p["reservedQuantity"]) == (200, 0)


def test_failed_without_registration_still_persists(aws, fn):
    result = fn("finalize_order").handler(
        {"orderId": "ORD-X", "executionArn": "exec-1", "status": "FAILED", "failure": {"Error": "Boom", "Cause": "c"}}
    )
    assert result["status"] == "FAILED"
    assert order_item(aws, "ORD-X")["failureError"] == "Boom"


# ---------------------------------------------------------------- send-notification ---
def test_notification_written_to_outbox(aws, fn):
    import boto3

    fn("register_order").handler(_registration())
    out = fn("send_notification").handler(
        {"orderId": "ORD-1001", "customerId": "CUST-101", "outcome": {"status": "CONFIRMED", "totalAmount": 154.9}}
    )
    assert out["notificationStatus"] == "SENT"
    body = boto3.client("s3", region_name="eu-central-1").get_object(Bucket=ENV["ORDER_BUCKET"], Key=out["location"])["Body"].read()
    message = json.loads(body)
    assert message["to"] == "ayse.yilmaz@example.com" and "confirmed" in message["subject"]
    assert out["location"].startswith("notifications/")  # outside incoming/: cannot retrigger the workflow


def test_notification_failure_and_skip(aws, fn):
    from orderlib.errors import NotificationDeliveryError

    fn("register_order").handler(_registration())
    with pytest.raises(NotificationDeliveryError):
        fn("send_notification").handler({"orderId": "ORD-1001", "customerId": "CUST-104", "outcome": {"status": "CONFIRMED"}})
    skipped = fn("send_notification").handler({"orderId": "ORD-1001", "outcome": {"status": "REJECTED"}})
    assert skipped["notificationStatus"] == "SKIPPED"


# ---------------------------------------------------------------- aggregate-orders ----
def _final(ddb, order_id, status, at, total=None, code=None):
    item = {"orderId": order_id, "sk": "ORDER", "status": status, "processedAt": at, "processedDate": at[:10], "totalQuantity": 1}
    if total is not None:
        item["totalAmount"] = Decimal(total)
    if code:
        item["rejectionCode"] = code
    ddb.Table(ENV["ORDERS_TABLE"]).put_item(Item=item)


def test_period_is_back_to_back_and_minute_aligned(fn):
    agg = fn("aggregate_orders").service
    start, end, trigger = agg.resolve_period({"scheduledTime": "2026-12-17T10:05:00Z", "periodMinutes": 5})
    assert (start.isoformat(), end.isoformat()) == ("2026-12-17T10:00:00+00:00", "2026-12-17T10:05:00+00:00")
    assert trigger["type"] == "SCHEDULED"
    nxt, _, _ = agg.resolve_period({"scheduledTime": "2026-12-17T10:10:00Z", "periodMinutes": 5})
    assert nxt == end  # next period starts exactly where this one ended


def test_report_counts_revenue_and_period_boundaries(aws, fn):
    _final(aws, "ORD-1", "CONFIRMED", "2026-12-16T23:58:00.000000Z", "100.10")  # previous day, inside period
    _final(aws, "ORD-2", "CONFIRMED", "2026-12-17T00:01:00.000000Z", "200.25")
    _final(aws, "ORD-3", "REJECTED", "2026-12-17T00:02:00.000000Z", code="CUSTOMER_BLOCKED")
    _final(aws, "ORD-4", "FAILED", "2026-12-17T00:03:00.000000Z")
    _final(aws, "ORD-5", "CONFIRMED", "2026-12-17T00:05:00.000000Z", "999.00")  # == end: excluded
    _final(aws, "ORD-6", "CONFIRMED", "2026-12-16T23:54:59.000000Z", "999.00")  # before start: excluded
    out = fn("aggregate_orders").handler({"scheduledTime": "2026-12-17T00:05:00Z", "periodMinutes": 10})
    summary = out["report"]["summary"]
    assert summary["totalProcessedOrders"] == 4
    assert summary["successfulOrders"] == 2
    assert summary["rejectedOrders"] == 1
    assert summary["failedOrders"] == 1
    assert summary["totalRevenue"] == 300.35
    assert out["report"]["rejectionsByReason"] == {"CUSTOMER_BLOCKED": 1}
    assert out["reportKey"] == "reports/2026/12/17/order-summary_20261216T2355Z_20261217T0005Z.json"


def test_empty_period_still_produces_a_report(aws, fn):
    out = fn("aggregate_orders").handler({"scheduledTime": datetime.now(UTC).isoformat(), "periodMinutes": 5})
    assert out["report"]["noOrdersInPeriod"] is True
    assert out["report"]["summary"]["totalProcessedOrders"] == 0
    assert out["report"]["summary"]["totalRevenue"] == 0
