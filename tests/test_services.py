"""Business rules tested on the services alone: no AWS, no moto, only in-memory fakes."""

from decimal import Decimal

import pytest

from orderlib.errors import (
    InvalidCatalogDataError,
    InvalidInputError,
    InvalidOrderStateError,
    NotificationDeliveryError,
    OrderConditionFailed,
    PaymentGatewayTemporaryError,
    StockConditionFailed,
    TransientError,
)


class FakeOrders:
    def __init__(self, *orders):
        self.by_id = {o["orderId"]: dict(o) for o in orders}
        self.notifications = []

    def get(self, order_id):
        return self.by_id.get(order_id)

    def get_items(self, order_id):
        return []

    def create(self, header):
        if header["orderId"] in self.by_id:
            return False
        self.by_id[header["orderId"]] = header
        return True

    def record_notification(self, order_id, status, now, location=None, note=None):
        self.notifications.append((order_id, status))


class FakePayments:
    """Keeps the record outside the service, like the database does."""

    def __init__(self, conflict=False):
        self.record, self.conflict = None, conflict

    def get(self, order_id):
        return self.record

    def start_attempt(self, order_id, amount, currency, method, now):
        self.record = self.record or {"orderId": order_id, "amount": amount, "currency": currency, "status": "PENDING", "attempts": 0}
        self.record["attempts"] += 1
        return self.record

    def record_temporary_error(self, order_id, message, now):
        self.record["lastError"] = message

    def capture(self, order_id, payment_id, now):
        if self.conflict:
            raise OrderConditionFailed("changed")
        self.record |= {"status": "CAPTURED", "paymentId": payment_id}


class FakeInventory:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    def _call(self, name):
        self.calls.append(name)
        if self.error:
            raise self.error

    def reserve(self, *args):
        self._call("reserve")

    def commit(self, *args):
        self._call("commit")

    def close(self, *args):
        self._call("close")


class FakeById(dict):
    """Customer or product repository."""


ORDER = {
    "orderId": "ORD-1",
    "executionArn": "exec-1",
    "status": "PENDING_PAYMENT",
    "inventoryStatus": "RESERVED",
    "totalAmount": Decimal("89.90"),
}
PRICING = {
    "lines": [{"productId": "P1", "quantity": 1, "unitPrice": 10, "lineTotal": 10}],
    "subtotal": 10,
    "discountRate": 0,
    "discountAmount": 0,
    "deliveryCharge": 0,
    "totalAmount": 10,
    "totalQuantity": 1,
    "currency": "USD",
}


# ---------------------------------------------------------------- payment -------------
def payment_service(fn, order=ORDER, payments=None):
    gateway = fn("payment_gateway").SimulatedPaymentGateway(temporary_failures=1)
    return fn("payment_service").PaymentService(FakeOrders(order), payments or FakePayments(), gateway)


def test_payment_state_survives_a_new_service_instance(fn):
    """Every retry may run in a new Lambda environment: nothing may depend on memory."""
    payments = FakePayments()
    with pytest.raises(PaymentGatewayTemporaryError):
        payment_service(fn, payments=payments).charge("ORD-1", Decimal("89.90"), "USD", "CREDIT_CARD", "tok_temporary_failure")
    first = payment_service(fn, payments=payments).charge("ORD-1", Decimal("89.90"), "USD", "CREDIT_CARD", "tok_temporary_failure")
    again = payment_service(fn, payments=payments).charge("ORD-1", Decimal("89.90"), "USD", "CREDIT_CARD", "tok_temporary_failure")
    assert first["status"] == "CAPTURED" and first["attempts"] == 2
    assert again["replayed"] is True and again["paymentId"] == first["paymentId"]


def test_amount_must_match_the_stored_order_total(fn):
    payments = FakePayments()
    with pytest.raises(InvalidOrderStateError, match="refusing to charge"):
        payment_service(fn, payments=payments).charge("ORD-1", Decimal("1.00"), "USD", "CREDIT_CARD", None)
    assert payments.record is None  # no attempt was made


@pytest.mark.parametrize("status", ["RECEIVED", "REJECTED", "FAILED"])
def test_only_an_order_waiting_for_payment_is_charged(fn, status):
    with pytest.raises(InvalidOrderStateError):
        payment_service(fn, order={**ORDER, "status": status}).charge("ORD-1", Decimal("89.90"), "USD", "CREDIT_CARD", None)


def test_concurrent_capture_is_retried(fn):
    with pytest.raises(TransientError):
        payment_service(fn, payments=FakePayments(conflict=True)).charge("ORD-1", Decimal("89.90"), "USD", "CREDIT_CARD", None)


# ---------------------------------------------------------------- finalization --------
def finalize(fn, orders, inventory, execution="exec-1", status="FAILED"):
    service = fn("order_finalization_service").OrderFinalizationService(orders, inventory)
    return service.finalize("ORD-1", execution, status, {}, {"Error": "Boom"})


@pytest.mark.parametrize("status", ["PENDING_PAYMENT", "CONFIRMED"])
def test_another_execution_cannot_close_the_order(fn, status):
    """A duplicate submission that fails technically must leave the original order alone."""
    orders, inventory = FakeOrders({**ORDER, "status": status}), FakeInventory()
    with pytest.raises(InvalidOrderStateError, match="another execution"):
        finalize(fn, orders, inventory, execution="exec-2")
    assert inventory.calls == [] and orders.get("ORD-1")["status"] == status


def test_final_order_is_never_changed_again(fn):
    inventory = FakeInventory()
    result = finalize(fn, FakeOrders({**ORDER, "status": "CONFIRMED"}), inventory)
    assert result["status"] == "CONFIRMED" and result["alreadyFinal"] is True and inventory.calls == []


def test_status_must_be_final(fn):
    with pytest.raises(InvalidInputError):
        finalize(fn, FakeOrders(ORDER), FakeInventory(), status="PENDING_PAYMENT")


# ---------------------------------------------------------------- reservation ---------
def reserve(fn, error=None, order=ORDER, pricing=PRICING, execution="exec-1"):
    service = fn("inventory_reservation_service").InventoryReservationService(FakeOrders(order), FakeInventory(error))
    return service.reserve("ORD-1", execution, pricing)


def test_reservation_results(fn):
    assert reserve(fn) == {"orderId": "ORD-1", "reserved": True}
    short = reserve(fn, StockConditionFailed(["P1"]))
    assert short["reserved"] is False and "P1" in short["reason"]
    assert reserve(fn, OrderConditionFailed())["replayed"] is True
    with pytest.raises(InvalidOrderStateError):
        reserve(fn, OrderConditionFailed(), execution="exec-2")


@pytest.mark.parametrize("change", [{"lines": []}, {"totalAmount": 0}, {"totalAmount": "abc"}, {"totalQuantity": 1.5}, {"currency": None}])
def test_reservation_refuses_bad_pricing(fn, change):
    with pytest.raises(InvalidInputError):
        reserve(fn, pricing={**PRICING, **change})


# ---------------------------------------------------------------- products, pricing ---
@pytest.mark.parametrize(
    "broken", [{"unitPrice": None}, {"unitPrice": Decimal("0")}, {"unitPrice": Decimal("-5")}, {"availableQuantity": None}]
)
def test_broken_catalogue_record_is_not_sold(fn, broken):
    products = FakeById(P1={"productId": "P1", "unitPrice": Decimal("5"), "availableQuantity": Decimal("3"), **broken})
    with pytest.raises(InvalidCatalogDataError):
        fn("product_availability_service").ProductAvailabilityService(products).check("P1", 1)


@pytest.mark.parametrize(
    "item", [{"unitPrice": 0}, {"unitPrice": -1}, {"unitPrice": None}, {"quantity": 0}, {"quantity": True}, {"productId": ""}]
)
def test_pricing_refuses_bad_lines(fn, item):
    line = {"productId": "P1", "unitPrice": 5, "quantity": 1, **item}
    with pytest.raises(InvalidInputError):
        fn("calculate_total").handler({"orderId": "ORD-1", "deliveryType": "STANDARD", "items": [line]})


# ---------------------------------------------------------------- order file ----------
@pytest.mark.parametrize(
    "raw",
    [
        b"[" * 60_000,  # absurd nesting
        b'{"orderId": ' + b"9" * 5_000 + b"}",  # absurd number
        b"\xff\xfe\x00",  # not UTF-8
        b"",
    ],
    ids=["nesting", "huge-number", "not-utf8", "empty"],
)
def test_hostile_files_are_rejections_not_crashes(fn, raw):
    order, errors = fn("order_validator").parse_and_validate(raw)
    assert order == {} and "not valid UTF-8 JSON" in errors[0]


def test_malformed_values_do_not_reach_the_order(fn):
    raw = b'{"orderId": "ORD-1\\n", "customerId": "\\ud800", "items": [{"productId": "P1", "quantity": -1}], "paymentToken": "a b"}'
    order, errors = fn("order_validator").parse_and_validate(raw)
    assert order == {"orderId": "ORD-1", "items": []}
    assert len(errors) == 5  # customerId, quantity, paymentMethod, deliveryType, paymentToken


def test_too_many_items(fn):
    items = ",".join(f'{{"productId": "P{i}", "quantity": 1}}' for i in range(26))
    _, errors = fn("order_validator").parse_and_validate(f'{{"items": [{items}]}}'.encode())
    assert any("at most 25" in e for e in errors)


# ---------------------------------------------------------------- notification --------
def notify(fn, email, outcome):
    sent = []

    class Outbox:
        def send(self, order_id, status, message):
            sent.append(message)
            return "location"

    customers = FakeById(C1={"customerId": "C1", "name": "Ada", "email": email})
    fn("notification_service").NotificationService(customers, FakeOrders(ORDER), Outbox()).notify("ORD-1", "C1", outcome)
    return sent[0]["body"]


@pytest.mark.parametrize(
    "payment_status, text",
    [("NONE", "not been charged"), ("DECLINED", "not been charged"), ("REFUNDED", "has been refunded"), ("CAPTURED", "return it to you")],
)
def test_failure_mail_tells_the_truth_about_the_payment(fn, payment_status, text):
    assert text in notify(fn, "ada@example.com", {"status": "FAILED", "paymentStatus": payment_status})


@pytest.mark.parametrize("email", ["", "@", "a b@example.com", "ada@example"])
def test_invalid_addresses_are_a_delivery_error(fn, email):
    with pytest.raises(NotificationDeliveryError):
        notify(fn, email, {"status": "FAILED"})


# ---------------------------------------------------------------- reporting, inputs ---
@pytest.mark.parametrize(
    "request_",
    [
        {"periodStart": "2026-12-17T10:00:00Z"},
        {"periodStart": "2026-12-17T10:00:00", "periodEnd": "2026-12-17T11:00:00"},  # no time zone
        {"periodStart": "2026-12-17T11:00:00Z", "periodEnd": "2026-12-17T10:00:00Z"},
        {"periodStart": "2020-01-01T00:00:00Z", "periodEnd": "2026-01-01T00:00:00Z"},
        {"scheduledTime": "yesterday"},
        {"periodMinutes": 0},
        {"periodMinutes": "5"},
    ],
)
def test_bad_reporting_periods_are_refused(fn, request_):
    with pytest.raises(InvalidInputError):
        fn("aggregate_orders").service.resolve_period(request_)


@pytest.mark.parametrize(
    "function, event",
    [
        ("validate_order", {"bucket": "b"}),
        ("register_order", {"orderId": "ORD-1", "order": {}}),
        ("check_customer", {}),
        ("check_product", {"productId": "P1", "quantity": "2"}),
        ("calculate_total", {"orderId": "ORD-1", "deliveryType": "DRONE", "items": [{}]}),
        ("reserve_inventory", {"orderId": "ORD-1", "executionArn": "e"}),
        ("process_payment", {"orderId": "ORD-1"}),
        ("process_payment", {"action": "CHARGE", "orderId": "ORD-1", "amount": -5, "currency": "USD", "paymentMethod": "PAYPAL"}),
        ("process_payment", {"action": "GIVE", "orderId": "ORD-1"}),
        ("finalize_order", {"orderId": "ORD-1", "status": "FAILED"}),
        ("send_notification", {"orderId": "ORD-1"}),
    ],
)
def test_every_handler_checks_its_own_input(fn, function, event):
    with pytest.raises(InvalidInputError):
        fn(function).handler(event)
