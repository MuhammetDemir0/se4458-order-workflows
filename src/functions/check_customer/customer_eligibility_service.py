"""Customer eligibility.

Rule: only customers whose status is ACTIVE may order. Unknown customers and every other
status (BLOCKED, SUSPENDED, ...) are not eligible.
"""

from orderlib.ports import CustomerRepository
from orderlib.util import log


class CustomerEligibilityService:
    def __init__(self, customers: CustomerRepository):
        self._customers = customers

    def check(self, customer_id: str) -> dict:
        customer = self._customers.get(customer_id)
        if customer is None:
            result = self._refused(customer_id, "CUSTOMER_NOT_FOUND", f"Customer {customer_id} does not exist")
        elif customer.get("status") != "ACTIVE":
            why = customer.get("statusReason", "no reason recorded")
            result = self._refused(customer_id, "CUSTOMER_BLOCKED", f"Customer {customer_id} is {customer.get('status')}: {why}")
        else:
            result = {"customerId": customer_id, "eligible": True, "name": customer.get("name")}
        log("customer_checked", customerId=customer_id, eligible=result["eligible"], reasonCode=result.get("reasonCode"))
        return result

    @staticmethod
    def _refused(customer_id, code, reason):
        return {"customerId": customer_id, "eligible": False, "reasonCode": code, "reason": reason}
