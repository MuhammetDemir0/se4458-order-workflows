"""check-customer handler: decide whether the customer may place orders.

Input : {"customerId"}
Output: {"customerId", "eligible", "reasonCode"?, "reason"?, "name"?}
"""

from customer_eligibility_service import CustomerEligibilityService

from orderlib.inputs import required_str
from orderlib.repositories import DynamoCustomerRepository

service = CustomerEligibilityService(customers=DynamoCustomerRepository())


def handler(event, context=None):
    return service.check(required_str(event, "customerId"))
