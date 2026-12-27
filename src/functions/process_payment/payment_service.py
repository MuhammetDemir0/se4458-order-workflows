"""Payments: idempotent charge and refund.

The stored payment record is the idempotency record: once a payment is CAPTURED, every later
charge for the same order returns that payment instead of charging again. Retries, redelivered
events and re-runs can therefore never double charge. Nothing is remembered in memory.

Failure classes are separate exception types so the state machine can treat them differently:
* PaymentGatewayTemporaryError -> Retry with exponential backoff and jitter
* PaymentDeclinedError         -> Catch, reject the order, release stock (no retry)
"""

from decimal import Decimal

from orderlib.errors import (
    InvalidOrderStateError,
    OrderConditionFailed,
    PaymentDeclinedError,
    PaymentGatewayTemporaryError,
    TransientError,
)
from orderlib.money import money
from orderlib.ports import OrderRepository, PaymentGateway, PaymentRepository
from orderlib.util import CONFIRMED, PENDING_PAYMENT, iso, log, utc_now


class PaymentService:
    def __init__(self, orders: OrderRepository, payments: PaymentRepository, gateway: PaymentGateway):
        self._orders = orders
        self._payments = payments
        self._gateway = gateway

    def charge(self, order_id: str, amount: Decimal, currency: str, method: str, token: str | None) -> dict:
        order = self._orders.get(order_id) or {}
        self._check_amount(order, order_id, amount)
        settled = self._settled_payment(order_id)
        if settled:
            return settled
        if order["status"] != PENDING_PAYMENT:
            raise InvalidOrderStateError(f"Order {order_id} is {order['status']} and cannot be charged")

        now = iso(utc_now())
        attempt = int(self._payments.start_attempt(order_id, amount, currency, method, now)["attempts"])
        try:
            payment_id = self._gateway.charge(order_id, amount, token, attempt)
        except PaymentGatewayTemporaryError as exc:
            self._payments.record_temporary_error(order_id, str(exc), now)
            log("payment_temporarily_failed", orderId=order_id, attempt=attempt)
            raise
        except PaymentDeclinedError as exc:
            reason = str(exc)
            self._store(order_id, lambda: self._payments.decline(order_id, reason, now))
            log("payment_declined", orderId=order_id, attempt=attempt, reason=reason)
            raise
        self._store(order_id, lambda: self._payments.capture(order_id, payment_id, now))
        log("payment_captured", orderId=order_id, paymentId=payment_id, amount=amount, attempts=attempt)
        return self._result(self._payments.get(order_id), replayed=False)

    def refund(self, order_id: str, reason: str) -> dict:
        """Compensation used when payment succeeded but a later step failed permanently."""
        payment = self._payments.get(order_id) or {}
        status = payment.get("status")
        if status == "REFUNDED":
            return {"orderId": order_id, "refunded": True, "replayed": True, "paymentId": payment["paymentId"]}
        if status != "CAPTURED":
            log("refund_not_needed", orderId=order_id, paymentStatus=status)
            return {"orderId": order_id, "refunded": False, "reason": "NOTHING_TO_REFUND"}
        if (self._orders.get(order_id) or {}).get("status") == CONFIRMED:
            # The confirmation did commit (only its response was lost): keep the money and the order.
            log("refund_skipped_order_confirmed", orderId=order_id)
            return {"orderId": order_id, "refunded": False, "reason": "ORDER_ALREADY_CONFIRMED"}

        self._store(order_id, lambda: self._payments.refund(order_id, reason, iso(utc_now())))
        log("payment_refunded", orderId=order_id, paymentId=payment["paymentId"], amount=payment["amount"])
        return {"orderId": order_id, "refunded": True, "paymentId": payment["paymentId"]}

    @staticmethod
    def _check_amount(order, order_id, amount):
        """The amount must be the total stored with the order, whatever the caller sends."""
        if "totalAmount" not in order:
            raise InvalidOrderStateError(f"Order {order_id} has no reserved total and cannot be charged")
        if money(order["totalAmount"]) != amount:
            raise InvalidOrderStateError(f"Order {order_id} costs {order['totalAmount']}, refusing to charge {amount}")

    def _settled_payment(self, order_id):
        payment = self._payments.get(order_id) or {}
        if payment.get("status") == "CAPTURED":
            log("payment_replayed", orderId=order_id, paymentId=payment["paymentId"])
            return self._result(payment, replayed=True)
        if payment.get("status") == "DECLINED":
            raise PaymentDeclinedError(f"Payment for {order_id} was already declined: {payment.get('declineReason')}")
        return None

    @staticmethod
    def _store(order_id, write):
        try:
            write()
        except OrderConditionFailed as exc:
            # Another attempt changed the payment first. The retry reads the stored result.
            raise TransientError(f"Payment of {order_id} changed concurrently: {exc}") from exc

    @staticmethod
    def _result(payment, replayed):
        fields = ("orderId", "paymentId", "status", "amount", "currency", "attempts")
        return {**{field: payment.get(field) for field in fields}, "replayed": replayed}
