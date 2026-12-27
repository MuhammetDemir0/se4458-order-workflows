"""aggregate-orders handler: build the order summary for one reporting period.

Storing the report in S3 is done by the state machine itself (S3 PutObject service
integration), so this function only reads.

Input : {"scheduledTime"?, "periodMinutes"?} from EventBridge Scheduler, or
        {"periodStart", "periodEnd"} (ISO-8601 with time zone) for a manual run
Output: {"report": {...}, "reportKey": "reports/YYYY/MM/DD/order-summary_<start>_<end>.json"}
"""

import os

from reporting_service import ReportingService

from orderlib.repositories import DynamoOrderRepository
from orderlib.util import to_jsonable

service = ReportingService(
    orders=DynamoOrderRepository(),
    default_period_minutes=int(os.environ.get("REPORT_PERIOD_MINUTES", "1440")),
    report_prefix=os.environ.get("REPORT_PREFIX", "reports/"),
)


def handler(event, context=None):
    return to_jsonable(service.create_report(event))
