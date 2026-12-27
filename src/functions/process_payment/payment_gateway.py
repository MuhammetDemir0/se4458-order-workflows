"""Simulated payment provider (the assignment allows simulation).

It decides by payment token, like the test card tokens of real payment providers:
    (missing) / tok_success   -> captured
    tok_temporary_failure     -> fails ``temporary_failures`` times, then captured
    tok_gateway_down          -> always temporarily unavailable (retries run out)
    tok_declined              -> declined by issuer (permanent)
    tok_insufficient_funds    -> declined, insufficient funds (permanent)

The gateway keeps no state. The attempt number comes from the stored payment record. A real
provider would replace only this class.
"""

import hashlib

from orderlib.errors import PaymentDeclinedError, PaymentGatewayTemporaryError

DECLINE_TOKENS = {
    "tok_declined": "Card declined by issuer",
    "tok_insufficient_funds": "Insufficient funds",
}


class SimulatedPaymentGateway:
    def __init__(self, temporary_failures: int):
        self._temporary_failures = temporary_failures

    def charge(self, order_id, amount, token, attempt):
        if token in DECLINE_TOKENS:
            raise PaymentDeclinedError(DECLINE_TOKENS[token])
        if token == "tok_gateway_down" or (token == "tok_temporary_failure" and attempt <= self._temporary_failures):
            raise PaymentGatewayTemporaryError(f"Gateway timeout on attempt {attempt}")
        # The orderId is the provider-side idempotency key: the same order always yields the
        # same payment, even if our process stops before it stores the result.
        return f"PAY-{hashlib.sha256(order_id.encode()).hexdigest()[:12].upper()}"
