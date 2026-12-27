"""Reporting: period calculation and aggregation of processed orders.

Reporting period: EventBridge Scheduler passes its own ``scheduledTime``. The period is
``[scheduledTime - periodMinutes, scheduledTime)`` with scheduledTime truncated to the
minute. Consecutive runs therefore cover back-to-back periods with no gap and no overlap,
and a retried run produces the same numbers under the same S3 key.
"""

from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal

from orderlib.errors import InvalidInputError
from orderlib.inputs import positive_int, required_str
from orderlib.money import money
from orderlib.ports import OrderRepository
from orderlib.util import CONFIRMED, FAILED, REJECTED, iso, log, parse_iso, utc_now

MAX_PERIOD = timedelta(days=366)


class ReportingService:
    def __init__(self, orders: OrderRepository, default_period_minutes: int, report_prefix: str):
        self._orders = orders
        self._default_period_minutes = default_period_minutes
        self._report_prefix = report_prefix

    def create_report(self, request: dict) -> dict:
        start, end, trigger = self.resolve_period(request)
        report = self._build_report(list(self._orders.find_processed(start, end)), start, end, trigger)
        fmt = "%Y%m%dT%H%MZ"
        key = f"{self._report_prefix}{end:%Y/%m/%d}/order-summary_{start:{fmt}}_{end:{fmt}}.json"
        log("report_aggregated", reportKey=key, **report["summary"])
        return {"report": report, "reportKey": key}

    def resolve_period(self, request: dict) -> tuple[datetime, datetime, dict]:
        if request.get("periodStart") or request.get("periodEnd"):
            start, end = self._timestamp(request, "periodStart"), self._timestamp(request, "periodEnd")
            trigger = {"type": "MANUAL"}
        else:
            minutes = positive_int(request, "periodMinutes") if request.get("periodMinutes") is not None else self._default_period_minutes
            scheduled = self._timestamp(request, "scheduledTime") if request.get("scheduledTime") else utc_now()
            end = scheduled.replace(second=0, microsecond=0)
            start = end - timedelta(minutes=min(minutes, 10**6))
            trigger = {
                "type": "SCHEDULED" if request.get("scheduledTime") else "MANUAL",
                "scheduledTime": request.get("scheduledTime"),
                "scheduleArn": request.get("scheduleArn"),
                "schedulerExecutionId": request.get("executionId"),
            }
        if end <= start:
            raise InvalidInputError("periodEnd must be after periodStart")
        if end - start > MAX_PERIOD:
            raise InvalidInputError(f"The reporting period may be at most {MAX_PERIOD.days} days")
        return start, end, {k: v for k, v in trigger.items() if v}

    @staticmethod
    def _timestamp(request, name):
        try:
            return parse_iso(required_str(request, name))
        except ValueError as exc:
            raise InvalidInputError(f"{name} must be an ISO-8601 timestamp with a time zone") from exc

    @staticmethod
    def _build_report(orders, start, end, trigger):
        status_counts = Counter(o["status"] for o in orders)
        confirmed = [o for o in orders if o["status"] == CONFIRMED]
        revenue = money(sum((o["totalAmount"] for o in confirmed), Decimal("0")))
        rejections = Counter(o.get("rejectionCode", "UNKNOWN") for o in orders if o["status"] == REJECTED)
        return {
            "reportType": "ORDER_SUMMARY",
            "generatedAt": iso(utc_now()),
            "period": {
                "start": iso(start),
                "end": iso(end),
                "endExclusive": True,
                "lengthMinutes": int((end - start).total_seconds() // 60),
                "basis": "processedAt (time the order reached its final status), UTC",
            },
            "trigger": trigger,
            "summary": {
                "totalProcessedOrders": len(orders),
                "successfulOrders": len(confirmed),
                "rejectedOrders": status_counts[REJECTED],
                "failedOrders": status_counts[FAILED],
                "totalRevenue": revenue,
                "averageOrderValue": money(revenue / len(confirmed)) if confirmed else money(0),
                "unitsSold": sum(int(o["totalQuantity"]) for o in confirmed),
                "currency": "USD",
            },
            "rejectionsByReason": dict(sorted(rejections.items())),
            "noOrdersInPeriod": not orders,
        }
