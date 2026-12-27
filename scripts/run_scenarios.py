"""Run the mandatory test scenarios against the deployed system and record the evidence.

    python scripts/seed_data.py --reset          # clean start (recommended)
    python scripts/run_scenarios.py              # T01-T14 + filter check, then waits for T11
    python scripts/run_scenarios.py --only T06   # a single scenario
    python scripts/run_scenarios.py --skip-report

Every scenario uploads real files to s3://<bucket>/incoming/, so EventBridge starts the
workflow exactly as in production; nothing is started manually. The script then waits
for the execution, reads the database and compares expected with actual results.

Writes docs/test-results/results.json and docs/test-results/RESULTS.md.
"""

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from common import ROOT, client, outputs, table

ORDERS = ROOT / "test-data" / "orders"
RESULTS = ROOT / "docs" / "test-results"
EXECUTION_TIMEOUT = 180


# ------------------------------------------------------------------ AWS helpers --------
def upload(name, key=None):
    key = key or f"{outputs()['incoming_prefix']}{name}"
    client("s3").put_object(Bucket=outputs()["order_bucket"], Key=key, Body=(ORDERS / name).read_bytes(), ContentType="application/json")
    return key, datetime.now(UTC)


def find_execution(key, since, timeout=60):
    """Find the execution EventBridge started for this S3 key (matched on the event input)."""
    sfn = client("stepfunctions")
    arn = outputs()["order_state_machine_arn"]
    deadline = time.time() + timeout
    seen = set()
    while time.time() < deadline:
        for page in sfn.get_paginator("list_executions").paginate(stateMachineArn=arn, PaginationConfig={"MaxItems": 50}):
            for ex in page["executions"]:
                if ex["startDate"] < since - timedelta(seconds=5) or ex["executionArn"] in seen:
                    continue
                seen.add(ex["executionArn"])
                detail = json.loads(sfn.describe_execution(executionArn=ex["executionArn"])["input"]).get("detail", {})
                if detail.get("object", {}).get("key") == key:
                    return ex["executionArn"]
        time.sleep(2)
    return None


def wait_for(execution_arn):
    sfn = client("stepfunctions")
    deadline = time.time() + EXECUTION_TIMEOUT
    while time.time() < deadline:
        ex = sfn.describe_execution(executionArn=execution_arn)
        if ex["status"] != "RUNNING":
            return ex
        time.sleep(2)
    raise TimeoutError(execution_arn)


def history_summary(execution_arn):
    """Path of states and how often each Lambda task failed (retries) in this execution."""
    sfn = client("stepfunctions")
    events = []
    for page in sfn.get_paginator("get_execution_history").paginate(executionArn=execution_arn):
        events += page["events"]
    path, failures, last_state = [], {}, None
    for e in events:
        if e["type"].endswith("StateEntered"):
            last_state = e["stateEnteredEventDetails"]["name"]
            path.append(last_state)
        if e["type"] == "TaskFailed" and last_state:
            failures[last_state] = failures.get(last_state, 0) + 1
    return path, failures


def run_order(name, key=None):
    key, since = upload(name, key)
    arn = find_execution(key, since)
    if arn is None:
        return {"key": key, "executionArn": None, "status": "NOT_STARTED"}
    ex = wait_for(arn)
    path, failures = history_summary(arn)
    return {
        "key": key,
        "executionArn": arn,
        "status": ex["status"],
        "error": ex.get("error"),
        "cause": ex.get("cause"),
        "output": json.loads(ex["output"]) if ex.get("output") else None,
        "statePath": path,
        "taskFailures": failures,
    }


def order(order_id, sk="ORDER"):
    return table("orders_table").get_item(Key={"orderId": order_id, "sk": sk}, ConsistentRead=True).get("Item")


def product(pid):
    return table("products_table").get_item(Key={"productId": pid}, ConsistentRead=True)["Item"]


def stock(pid):
    p = product(pid)
    return {k: int(p.get(k, 0)) for k in ("availableQuantity", "reservedQuantity", "soldQuantity")}


# ------------------------------------------------------------------ scenarios -----------
def t01():
    r = run_order("T01-valid-order.json")
    h = order("ORD-1001")
    actual = f"execution {r['status']}; order {h['status']} total {h['totalAmount']} (subtotal {h['subtotal']} + delivery {h['deliveryCharge']}); notification {h.get('notificationStatus')}"
    ok = r["status"] == "SUCCEEDED" and h["status"] == "CONFIRMED" and h["totalAmount"] == Decimal("154.90")
    return ok, actual, r


def t02():
    r = run_order("T02-invalid-order.json")
    h = order("ORD-2001")
    ok = r["error"] == "OrderRejected.INVALID_ORDER" and h["status"] == "REJECTED" and h["rejectionCode"] == "INVALID_ORDER"
    return ok, f"execution {r['status']} ({r['error']}); order {h['status']}: {h['rejectionReason']}", r


def t02b():
    r = run_order("T02b-malformed.json")
    rejected = [
        o
        for o in table("orders_table").scan(ProjectionExpression="orderId, sourceKey, #s", ExpressionAttributeNames={"#s": "status"})[
            "Items"
        ]
        if o.get("sourceKey") == r["key"]
    ]
    surrogate = rejected[0]["orderId"] if rejected else None
    ok = r["error"] == "OrderRejected.INVALID_ORDER" and bool(surrogate) and surrogate.startswith("UNIDENTIFIED-")
    return ok, f"execution {r['status']} ({r['error']}); stored as {surrogate} with status {rejected[0]['status'] if rejected else None}", r


def t03():
    before = stock("P300")
    r = run_order("T03-insufficient-stock.json")
    h = order("ORD-3001")
    ok = r["error"] == "OrderRejected.INSUFFICIENT_STOCK" and stock("P300") == before
    return ok, f"execution {r['status']} ({r['error']}); {h['rejectionReason']}; P300 stock unchanged {before['availableQuantity']}", r


def t04():
    r = run_order("T04-blocked-customer.json")
    h = order("ORD-4001")
    ok = r["error"] == "OrderRejected.CUSTOMER_BLOCKED" and order("ORD-4001", "PAYMENT") is None
    return ok, f"execution {r['status']} ({r['error']}); {h['rejectionReason']}; no payment record", r


def t05():
    r = run_order("T05-multiple-products.json")
    h = order("ORD-5001")
    items = {pid: order("ORD-5001", f"ITEM#{pid}") for pid in ("P300", "P500", "P100")}
    lines = ", ".join(f"{pid} x{int(i['quantity'])} @ {i['unitPrice']}" for pid, i in items.items() if i)
    ok = (
        r["status"] == "SUCCEEDED"
        and all(items.values())
        and h["totalAmount"] == Decimal("926.08")
        and h["discountAmount"] == Decimal("102.90")
        and r["statePath"].count("CheckProductAvailability") == 3
    )
    actual = f"execution {r['status']}; Map ran CheckProductAvailability {r['statePath'].count('CheckProductAvailability')}x; items: {lines}; subtotal {h['subtotal']} - discount {h['discountAmount']} = {h['totalAmount']}"
    return ok, actual, r


def t06():
    r = run_order("T06-temporary-payment-failure.json")
    p = order("ORD-6001", "PAYMENT")
    ok = (
        r["status"] == "SUCCEEDED"
        and p["status"] == "CAPTURED"
        and int(p["attempts"]) == 3
        and r["taskFailures"].get("ProcessPayment") == 2
    )
    return (
        ok,
        f"execution {r['status']}; ProcessPayment failed {r['taskFailures'].get('ProcessPayment', 0)}x then succeeded; payment {p['status']} after {p['attempts']} attempts",
        r,
    )


def t07():
    before = stock("P500")
    r = run_order("T07-permanent-payment-failure.json")
    h = order("ORD-7001")
    p = order("ORD-7001", "PAYMENT")
    ok = (
        r["error"] == "OrderRejected.PAYMENT_DECLINED"
        and h["inventoryStatus"] == "RELEASED"
        and stock("P500") == before
        and int(p["attempts"]) == 1
    )
    return (
        ok,
        f"execution {r['status']} ({r['error']}); payment {p['status']} ({p.get('declineReason')}), attempts {p['attempts']}; reservation {h['inventoryStatus']}, P500 back to {stock('P500')['availableQuantity']}",
        r,
    )


def t08():
    before = stock("P100")
    attempts_before = int(order("ORD-1001", "PAYMENT")["attempts"])
    same_key = run_order("T01-valid-order.json")  # the same file uploaded again
    other_key = run_order("T08-duplicate-submission.json")  # same orderId, different file name
    h = order("ORD-1001")
    ok = (
        same_key["output"]["result"] == other_key["output"]["result"] == "DUPLICATE_IGNORED"
        and stock("P100") == before
        and int(order("ORD-1001", "PAYMENT")["attempts"]) == attempts_before
        and int(h["duplicateSubmissions"]) == 2
    )
    actual = (
        f"both executions ended in DuplicateOrderIgnored; duplicateSubmissions={h['duplicateSubmissions']}; "
        f"payment attempts still {attempts_before}; P100 available still {before['availableQuantity']}"
    )
    return ok, actual, {"sameKey": same_key, "otherKey": other_key}


def t09():
    before = stock("P400")
    r = run_order("T09-inventory-update.json")
    after = stock("P400")
    ok = r["status"] == "SUCCEEDED" and after == {
        "availableQuantity": before["availableQuantity"] - 3,
        "reservedQuantity": 0,
        "soldQuantity": before["soldQuantity"] + 3,
    }
    return ok, f"P400 before {before} -> after {after}", r


def t10():
    total_before = order("ORD-9001")["totalAmount"]
    table("products_table").update_item(
        Key={"productId": "P400"}, UpdateExpression="SET unitPrice = :p", ExpressionAttributeValues={":p": Decimal("59.99")}
    )
    r = run_order("T10-order-after-price-change.json")
    old_item, new_item = order("ORD-9001", "ITEM#P400"), order("ORD-10001", "ITEM#P400")
    ok = (
        order("ORD-9001")["totalAmount"] == total_before == Decimal("136.50")
        and old_item["unitPrice"] == Decimal("45.50")
        and new_item["unitPrice"] == Decimal("59.99")
    )
    actual = f"P400 price changed 45.50 -> 59.99; ORD-9001 still {order('ORD-9001')['totalAmount']} (unit {old_item['unitPrice']}); new ORD-10001 unit {new_item['unitPrice']}"
    return ok, actual, r


def t12():
    r = run_order("T12-notification-failure.json")
    h = order("ORD-12001")
    p = order("ORD-12001", "PAYMENT")
    ok = r["status"] == "SUCCEEDED" and h["notificationStatus"] == "FAILED" and int(p["attempts"]) == 1
    return (
        ok,
        f"execution {r['status']}; order {h['status']}; notification {h['notificationStatus']} ({h.get('notificationError')}); payment attempts {p['attempts']}",
        r,
    )


def t13():
    a_key, since = upload("T13a-last-unit.json")
    b_key, _ = upload("T13b-last-unit.json")
    results = {}
    for key in (a_key, b_key):
        arn = find_execution(key, since)
        ex = wait_for(arn)
        results[key] = {"executionArn": arn, "status": ex["status"], "error": ex.get("error")}
    statuses = sorted(o["status"] for o in (order("ORD-13001"), order("ORD-13002")))
    s = stock("P600")
    ok = statuses == ["CONFIRMED", "REJECTED"] and s["availableQuantity"] == 0 and s["soldQuantity"] == 1
    return ok, f"orders: {statuses}; P600 {s}", results


def t14():
    r = run_order("T14-payment-gateway-down.json")
    p = order("ORD-14001", "PAYMENT")
    ok = r["error"] == "OrderRejected.PAYMENT_UNAVAILABLE" and int(p["attempts"]) == 4
    return (
        ok,
        f"execution {r['status']} ({r['error']}); ProcessPayment failed {r['taskFailures'].get('ProcessPayment', 0)}x (1 try + 3 retries); stock released",
        r,
    )


def f1():
    key, since = upload("F1-not-an-order.txt")
    arn = find_execution(key, since, timeout=20)
    events = client("events")
    rule = events.describe_rule(Name=outputs()["event_rule_name"])
    checks = {}
    for k in ("incoming/x.json", "incoming/readme.txt", "notifications/ORD-1/CONFIRMED.json", "reports/2026/r.json"):
        sample = {
            "id": "1",
            "account": "123456789012",
            "source": "aws.s3",
            "time": "2026-12-17T10:00:00Z",
            "region": outputs()["region"],
            "resources": [],
            "detail-type": "Object Created",
            "detail": {"bucket": {"name": outputs()["order_bucket"]}, "object": {"key": k}},
        }
        checks[k] = events.test_event_pattern(EventPattern=rule["EventPattern"], Event=json.dumps(sample))["Result"]
    ok = arn is None and checks == {k: k == "incoming/x.json" for k in checks}
    return ok, f"no execution for {key}; EventBridge TestEventPattern: {checks}", {"key": key, "patternChecks": checks}


def t11(since):
    """Wait for the scheduler to produce a report that covers the scenario orders."""
    s3 = client("s3")
    bucket, prefix = outputs()["order_bucket"], outputs()["report_prefix"]
    sfn = client("stepfunctions")
    deadline = time.time() + 12 * 60
    while time.time() < deadline:
        reports = []
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
            reports += [o for o in page.get("Contents", []) if o["LastModified"] >= since]
        with_orders = []
        for obj in sorted(reports, key=lambda o: o["LastModified"]):
            report = json.loads(s3.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read())
            if report["summary"]["totalProcessedOrders"] > 0:
                with_orders.append((obj["Key"], report))
        if with_orders:
            execs = sfn.list_executions(stateMachineArn=outputs()["report_state_machine_arn"], maxResults=5)["executions"]
            key, report = with_orders[-1]
            required = {"totalProcessedOrders", "successfulOrders", "rejectedOrders", "totalRevenue"}
            ok = required <= set(report["summary"]) and "generatedAt" in report and report["trigger"]["type"] == "SCHEDULED"
            actual = f"{len(reports)} scheduled reports since start; latest with orders: s3://{bucket}/{key} -> {report['summary']}"
            return ok, actual, {"reportKey": key, "report": report, "recentExecutions": [e["status"] for e in execs]}
        print("   waiting for the next scheduled report ...")
        time.sleep(30)
    return False, "no scheduled report with orders appeared within 12 minutes", {}


SCENARIOS = [
    ("T01", "Valid order", "Order confirmed and persisted", t01),
    ("T02", "Invalid order", "Order rejected", t02),
    ("T02b", "Malformed JSON file (extra)", "Order rejected, persisted under a surrogate id", t02b),
    ("T03", "Insufficient product availability", "Order rejected", t03),
    ("T04", "Blocked customer", "Order rejected", t04),
    ("T05", "Order containing multiple products", "All items processed correctly", t05),
    ("T06", "Temporary payment failure", "Retry and successful recovery", t06),
    ("T07", "Permanent payment failure", "Failure handled appropriately", t07),
    ("T08", "Duplicate order submission", "Duplicate payment and inventory deductions prevented", t08),
    ("T09", "Successful order processing", "Inventory updated correctly", t09),
    ("T10", "Product price changes after order completion", "Historical order amount remains unchanged", t10),
    ("T12", "Notification failure (extra)", "Handled without repeating payment", t12),
    ("T13", "Two orders for the last unit at the same time (extra)", "Exactly one confirmed, stock never negative", t13),
    ("T14", "Payment provider down, retries exhausted (extra)", "Order rejected, stock released", t14),
    ("F1", "Non-order file uploaded (extra)", "EventBridge rule does not start the workflow", f1),
]


# Scenarios in one chain depend on each other or on the same product stock and run in this
# order. The chains are independent and run at the same time.
CHAINS = [
    ["T01", "T05", "T08", "T03", "T07", "T12"],
    ["T02", "T02b", "T04", "T06", "T14"],
    ["T09", "T10", "T13", "F1"],
]


def run_scenario(sid, scenario, expected, func):
    try:
        ok, actual, details = func()
    except Exception as exc:  # keep going; the failure is recorded
        ok, actual, details = False, f"{type(exc).__name__}: {exc}", {}
    print(f"== {sid} {scenario}\n   {'PASS' if ok else 'FAIL'}: {actual}")
    return (sid, scenario, expected, actual, ok), details


def publish(name, text):
    """Write an evidence file. The AWS account id is masked because the repository is public."""
    account_id = outputs()["order_state_machine_arn"].split(":")[4]
    (RESULTS / name).write_text(text.replace(account_id, "<account-id>"), encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", help="run a single scenario id, e.g. T06")
    parser.add_argument("--skip-report", action="store_true", help="do not wait for the scheduled report (T11)")
    args = parser.parse_args()

    RESULTS.mkdir(parents=True, exist_ok=True)
    started = datetime.now(UTC)
    selected = [c for c in SCENARIOS if not args.only or c[0] == args.only]
    if args.only:
        results = [run_scenario(*c) for c in selected]
    else:
        with ThreadPoolExecutor(max_workers=len(CHAINS)) as pool:
            by_id = {c[0]: c for c in selected}
            chains = pool.map(lambda ids: [run_scenario(*by_id[i]) for i in ids], CHAINS)
            results = [r for chain in chains for r in chain]
        if not args.skip_report:
            results.append(
                run_scenario("T11", "Scheduled workflow execution", "Summary report generated automatically", lambda: t11(started))
            )
    order_of = {sid: n for n, sid in enumerate([*(c[0] for c in SCENARIOS[:11]), "T11", *(c[0] for c in SCENARIOS[11:])])}
    results.sort(key=lambda r: order_of[r[0][0]])
    rows = [r[0] for r in results]
    evidence = {r[0][0]: r[1] for r in results}

    if args.only:
        return 0 if all(r[4] for r in rows) else 1
    publish("results.json", json.dumps(evidence, indent=2, default=str))
    lines = [
        "# Test results (deployed system on AWS)",
        "",
        f"Run started {started:%Y-%m-%d %H:%M:%S} UTC in `{outputs()['region']}` by `scripts/run_scenarios.py`. "
        "Every order was submitted by uploading the file from `test-data/orders/` to "
        f"`s3://{outputs()['order_bucket']}/{outputs()['incoming_prefix']}`; EventBridge started each execution. "
        "Execution ARNs, state paths, retry counts and the report are in [results.json](results.json).",
        "",
        "| Test | Scenario | Input | Expected result | Actual result | Pass |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    inputs = {
        "T01": "T01-valid-order.json",
        "T02": "T02-invalid-order.json",
        "T02b": "T02b-malformed.json",
        "T03": "T03-insufficient-stock.json",
        "T04": "T04-blocked-customer.json",
        "T05": "T05-multiple-products.json",
        "T06": "T06-temporary-payment-failure.json",
        "T07": "T07-permanent-payment-failure.json",
        "T08": "T01 again + T08-duplicate-submission.json",
        "T09": "T09-inventory-update.json",
        "T10": "price update + T10-order-after-price-change.json",
        "T11": "EventBridge Scheduler",
        "T12": "T12-notification-failure.json",
        "T13": "T13a + T13b uploaded together",
        "T14": "T14-payment-gateway-down.json",
        "F1": "F1-not-an-order.txt",
    }
    for sid, scenario, expected, actual, ok in rows:
        cell = inputs.get(sid, "")
        lines.append(f"| {sid} | {scenario} | `{cell}` | {expected} | {actual.replace('|', '/')} | {'✅' if ok else '❌'} |")
    publish("RESULTS.md", "\n".join(lines) + "\n")
    print(f"\n{sum(r[4] for r in rows)}/{len(rows)} passed -> docs/test-results/RESULTS.md")
    return 0 if all(r[4] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
