# Serverless Order Processing with AWS Workflows

[![CI](https://github.com/MuhammetDemir0/se4458-order-workflows/actions/workflows/ci.yml/badge.svg)](https://github.com/MuhammetDemir0/se4458-order-workflows/actions/workflows/ci.yml)

SE 4458 Software Architecture & Design of Modern Large Scale Systems, Assignment 3 (Group A, order processing).

**Student:** Muhammet Demir · **Student No:** 22070006013 · Individual submission

An event-driven, serverless order-processing system on AWS. Dropping an order file into S3 starts
a Step Functions workflow (through EventBridge) that validates the order, checks the customer and
every product **in parallel**, prices the order, reserves stock atomically, takes a (simulated)
payment with retries, confirms or rejects the order, updates the inventory and notifies the
customer. An EventBridge Scheduler runs a second workflow that writes a sales summary report to S3.

| Item | Link |
| --- | --- |
| Source code | https://github.com/MuhammetDemir0/se4458-order-workflows |
| Demo video | `<add the YouTube / Google Drive link>` |
| Test results on AWS | [docs/test-results/RESULTS.md](docs/test-results/RESULTS.md) |
| Data model | [database/data-model.md](database/data-model.md) |

Region: `eu-central-1` (Frankfurt). Everything is created with Terraform ([infra/](infra/)).

## Contents

1. [Architecture](#1-architecture)
2. [Service-oriented design and Lambda functions](#2-service-oriented-design-and-lambda-functions)
3. [Order processing workflow](#3-order-processing-workflow)
4. [Scheduled reporting workflow](#4-scheduled-reporting-workflow)
5. [Standard vs Express workflows](#5-standard-vs-express-workflows)
6. [Database design and selection](#6-database-design-and-selection)
7. [Event-driven and scheduled triggers](#7-event-driven-and-scheduled-triggers)
8. [Monitoring and failure handling](#8-monitoring-and-failure-handling)
9. [Business assumptions and design decisions](#9-business-assumptions-and-design-decisions)
10. [Test scenarios and results](#10-test-scenarios-and-results)
11. [Deployment and configuration](#11-deployment-and-configuration)
12. [Cost analysis (AWS vs Azure)](#12-cost-analysis-aws-vs-azure)
13. [Architecture and scalability questions](#13-architecture-and-scalability-questions)
14. [Known limitations](#14-known-limitations)
15. [Repository layout](#15-repository-layout)

---

## 1. Architecture

```mermaid
flowchart LR
    C([Client / ERP<br/>uploads order JSON]) -->|PutObject<br/>incoming/ORD-1001.json| S3

    subgraph AWS["AWS eu-central-1"]
        S3[(S3 order bucket<br/>incoming/ · notifications/ · reports/)]
        EB{{EventBridge rule<br/>aws.s3 · Object Created<br/>key = incoming/*.json}}
        DLQ[(SQS DLQ<br/>undeliverable events)]
        SFN1[[Step Functions STANDARD<br/>order-processing]]
        SCH{{EventBridge Scheduler<br/>rate 5 min / cron 23:00}}
        SFN2[[Step Functions STANDARD<br/>order-reporting]]

        subgraph L["Lambda (Python 3.13, arm64) + shared layer"]
            V[validate-order]
            R[register-order]
            CC[check-customer]
            CP[check-product]
            CT[calculate-total]
            RI[reserve-inventory]
            PP[process-payment]
            FO[finalize-order]
            SN[send-notification]
            AO[aggregate-orders]
        end

        subgraph DB["DynamoDB (on-demand)"]
            TC[(customers)]
            TP[(products)]
            TO[(orders<br/>header · items · payment<br/>GSI processedDate/processedAt)]
        end

        CW[CloudWatch Logs · metrics · dashboard<br/>X-Ray traces]
    end

    S3 -- all S3 events --> EB
    EB -- matching events only --> SFN1
    EB -. delivery failed .-> DLQ
    SFN1 --> V & R & CC & CP & CT & RI & PP & FO & SN
    V -->|GetObject| S3
    SN -->|PutObject notifications/| S3
    R & RI & PP & FO & SN --> TO
    CC & SN --> TC
    CP & RI & FO --> TP
    SFN1 -->|UpdateItem on notification failure| TO
    SCH -->|StartExecution<br/>scheduledTime| SFN2
    SFN2 --> AO
    AO -->|Query GSI| TO
    SFN2 -->|PutObject reports/| S3
    SFN1 & SFN2 & L -.-> CW
```

How the pieces fit together:

* **S3 is only the inbox and outbox.** Order files arrive under `incoming/`; the system writes
  simulated e-mails to `notifications/` and reports to `reports/`. All business data (customers,
  prices, stock, orders, payments) lives in DynamoDB.
* **EventBridge filters, Step Functions orchestrates, Lambdas do one job each.** The bucket sends
  every S3 event to EventBridge. The rule passes only `Object Created` events for
  `incoming/*.json` in this bucket. The system's own writes (`notifications/`, `reports/`) can
  therefore never start the workflow again (no recursion).
* **The state machine owns the flow:** ordering, branching, parallelism, retries, error handling
  and compensation. The Lambdas hold the business rules (§2). Two steps call AWS
  services directly with no Lambda in between (DynamoDB `UpdateItem`, S3 `PutObject`).
* **Least privilege:** each Lambda has its own IAM role that allows only the table, index or S3
  prefix it needs (see `local.functions` in [infra/lambda.tf](infra/lambda.tf)).

## 2. Service-oriented design and Lambda functions

Each Lambda function is an independent service: one responsibility, a documented JSON contract
(input and output are in the docstring of each handler), its own deployment package and its own IAM
role. Services never call each other. Step Functions composes them, so a service can be changed,
tested, scaled or replaced alone.

Inside every function the code has the same layers:

```mermaid
flowchart LR
    SF[Step Functions] -->|JSON| H["<b>Handler</b><br/>process_payment.py<br/>checks the input, wires the service,<br/>converts the output"]
    H --> S["<b>Business service</b><br/>payment_service.py<br/>all rules and decisions"]
    S --> P["<b>Interfaces</b><br/>orderlib/ports.py<br/>PaymentRepository, PaymentGateway, ..."]
    R["<b>Repositories</b><br/>orderlib/repositories/<br/>DynamoDB and S3 calls"] -.->|implements| P
    G["<b>Gateway</b><br/>payment_gateway.py<br/>simulated provider"] -.->|implements| P
    R --> D[(DynamoDB / S3)]
```

| Layer | May do | May not do |
| --- | --- | --- |
| Handler `<name>.py` | validate the input, create the service with its repositories, call it | contain business rules, access data |
| Service `*_service.py` | business rules and decisions, using the interfaces it gets in its constructor | import `boto3`, know DynamoDB or S3, keep state in memory |
| Repository `orderlib/repositories/` | read and write data, transactions, translate AWS errors | decide what an order may do |

* **This is enforced, not only documented.** [tests/test_architecture.py](tests/test_architecture.py)
  fails the build if a handler skips its service, or if a handler or service uses the AWS SDK.
* **Business rules are tested without AWS.** [tests/test_services.py](tests/test_services.py) runs
  the services with small in-memory fakes instead of repositories.
* **No state in memory.** Payment status, amount and attempt counter are stored in DynamoDB. A retry
  that runs in a new Lambda environment continues from the stored record.
* **Validation at every boundary.** The order file is validated once in full (A1), and each service
  also checks its own input: `process-payment` only charges the exact total stored with the order,
  and `finalize-order` only accepts the execution that registered the order (A15).
* **No public API.** The only entry point is the private S3 bucket. All functions are invoked by
  Step Functions through IAM, so there is no endpoint that would need an API gateway.

Code shared by several services (interfaces, repositories, input checks, error types, Decimal money
arithmetic) is in the `orderlib` layer ([src/layer/python/orderlib](src/layer/python/orderlib)). It
holds no business rules.

| Function | Responsibility | Reads | Writes | Used in |
| --- | --- | --- | --- | --- |
| [validate-order](src/functions/validate_order/validate_order.py) | Reads the S3 file and validates its structure; returns `valid` + errors | S3 `incoming/` | – | order |
| [register-order](src/functions/register_order/register_order.py) | **Idempotency gate**: conditional put on `orderId`, detects duplicates | orders | orders | order |
| [check-customer](src/functions/check_customer/check_customer.py) | Customer eligibility (`status = ACTIVE`) | customers | – | order (Parallel) |
| [check-product](src/functions/check_product/check_product.py) | Availability and current price of **one** order line | products | – | order (Map) |
| [calculate-total](src/functions/calculate_total/calculate_total.py) | Pricing: subtotal, 10 % discount above $500, $15 express delivery | – (pure) | – | order |
| [reserve-inventory](src/functions/reserve_inventory/reserve_inventory.py) | **Atomic** stock reservation for all lines + order items with purchase-time prices | orders | orders, products | order |
| [process-payment](src/functions/process_payment/process_payment.py) | Simulated payment provider; idempotent CHARGE and REFUND | orders | orders | order |
| [finalize-order](src/functions/finalize_order/finalize_order.py) | Final status. CONFIRMED commits the reservation; REJECTED/FAILED releases it | orders | orders, products | order |
| [send-notification](src/functions/send_notification/send_notification.py) | Simulated e-mail to the S3 outbox; records the notification status | customers | S3 `notifications/`, orders | order |
| [aggregate-orders](src/functions/aggregate_orders/aggregate_orders.py) | Report period calculation and aggregation from the GSI | orders (GSI) | – | reporting |

Errors are Python exception classes ([errors.py](src/layer/python/orderlib/errors.py)). Step
Functions receives the class name as the error name, so Retry/Catch rules can tell a temporary
failure (`PaymentGatewayTemporaryError`, `TransientError`) from a permanent one
(`PaymentDeclinedError`). A business result that is not an error (invalid order, blocked customer,
stock gone) is returned as data and decided by a Choice state.

## 3. Order processing workflow

Definition: [statemachines/order-processing.asl.json](statemachines/order-processing.asl.json)
(Amazon States Language, **JSONata** query language, Standard type).

```mermaid
flowchart TD
    start((S3 event)) --> V[ValidateOrder<br/><i>Task</i>]
    V --> R[RegisterOrder<br/><i>Task · idempotency</i>]
    R --> D{IsDuplicateSubmission<br/><i>Choice</i>}
    D -- duplicate --> DUP([DuplicateOrderIgnored<br/>Succeed])
    D -- new --> IV{IsOrderValid<br/><i>Choice</i>}
    IV -- invalid --> RJ
    IV -- valid --> P

    subgraph P[CheckCustomerAndProducts · Parallel]
        direction LR
        CC[CheckCustomerEligibility<br/><i>Task</i>]
        subgraph M[CheckEachOrderItem · Map, max 5 concurrent]
            CP[CheckProductAvailability<br/><i>Task per item</i>]
        end
    end

    P --> E{EvaluateChecks<br/><i>Choice</i>}
    E -- blocked / unknown customer --> RJ
    E -- any line unavailable --> RJ
    E -- ok --> CT[CalculateOrderTotal<br/><i>Task</i>]
    CT --> RI[ReserveInventory<br/><i>Task · transaction</i>]
    RI --> W{WasStockReserved<br/><i>Choice</i>}
    W -- lost the race --> RJ
    W -- reserved --> PP[ProcessPayment<br/><i>Task · Retry 3x backoff</i>]
    PP -- declined / retries exhausted --> RJ
    PP -- unknown error --> RF
    PP -- captured --> CO[ConfirmOrder<br/><i>Task · commit inventory</i>]
    CO -- fails after retries --> RF[RefundPayment<br/><i>compensation</i>]
    RF --> MF[MarkOrderFailed<br/><i>release stock</i>]
    RJ[RejectOrder<br/><i>Task · release stock</i>] --> N
    CO --> N[NotifyCustomer<br/><i>Task</i>]
    MF --> N
    N -- failure caught --> NF[RecordNotificationFailure<br/><i>DynamoDB UpdateItem</i>]
    N --> RO{RouteByOutcome<br/><i>Choice</i>}
    NF --> RO
    RO -- CONFIRMED --> OK([OrderConfirmed<br/>Succeed])
    RO -- REJECTED --> REJ([OrderRejected<br/>Fail: OrderRejected.CODE])
    RO -- FAILED --> FAIL([OrderProcessingFailed<br/>Fail])
```

### Sequence, dependencies and data passed between states

| Step | Why here (dependency) | Data in → out |
| --- | --- | --- |
| ValidateOrder | Everything needs a parsed order | S3 event `detail.bucket/object` → `{valid, orderId, order, errors, payloadHash}` |
| RegisterOrder | Must run **before any side effect**, so a duplicate never reaches payment or stock | validation + `executionArn` → `{duplicate, existingStatus, samePayload}` |
| IsDuplicateSubmission / IsOrderValid | Invalid orders are still registered first so the rejection is persisted once | – |
| CheckCustomerAndProducts (**Parallel**) | Customer and product checks are independent: both need only the validated order | `{order}` → `[customerResult, [itemResult…]]` |
| CheckEachOrderItem (**Map**) | One iteration per order line, up to 5 at the same time | `{productId, quantity}` → `{available, unitPrice, productName, reasonCode}` |
| EvaluateChecks | Needs **both** branch results | `$customer`, `$stock` → rejection code or continue |
| CalculateOrderTotal | Needs prices from the Map | `$stock`, `deliveryType` → `{lines, subtotal, discountAmount, deliveryCharge, totalAmount}` |
| ReserveInventory | Needs the final lines/prices; must precede payment so no one pays for stock that is gone | `$pricing` → `{reserved, reasonCode}` |
| ProcessPayment | Needs the total and a reservation | `{amount, paymentMethod, paymentToken}` → `{paymentId, status, attempts}` |
| ConfirmOrder / RejectOrder / MarkOrderFailed | Needs the payment outcome | → persisted order `{status, totalAmount, rejectionCode, inventoryStatus}` |
| NotifyCustomer | Only after the result is persisted, so a notification problem cannot change it | `$outcome` → `{notificationStatus}` |
| RouteByOutcome | Picks the terminal state from the persisted status | – |

Data passing uses Step Functions **variables** (`Assign`): `$orderId`, `$order`, `$validation`,
`$registration`, `$customer`, `$stock`, `$pricing`, `$reservation`, `$payment`, `$outcome`,
`$rejection`, `$failure`. Later states read exactly the variables they need. No state has to
carry the entire history in its payload, which keeps payloads small (well below the 256 KB limit).

### Retry and Catch configuration

| State | Retry | Catch |
| --- | --- | --- |
| Every Lambda task | `Lambda.ServiceException`, `Lambda.AWSLambdaException`, `Lambda.SdkClientException`, `Lambda.TooManyRequestsException`, `TransientError` → 1 s, ×2 backoff, full jitter, 3–5 attempts | see below |
| ProcessPayment | `PaymentGatewayTemporaryError` → 3 retries (4 attempts), 2 s → 4 s → 8 s (max 10 s), full jitter | `PaymentDeclinedError` → RejectOrder (`PAYMENT_DECLINED`); `PaymentGatewayTemporaryError` (retries exhausted) → RejectOrder (`PAYMENT_UNAVAILABLE`); anything else → RefundPayment |
| ConfirmOrder | 5 attempts | `States.ALL` → RefundPayment → MarkOrderFailed (**saga compensation**) |
| ValidateOrder | 3 attempts | `States.ALL` → OrderProcessingFailed (file unreadable, nothing to persist) |
| Register / checks / pricing / reservation | 3–4 attempts | `States.ALL` → MarkOrderFailed (status FAILED, reserved stock released) |
| NotifyCustomer | 2 attempts | `States.ALL` → RecordNotificationFailure (order result unchanged, payment not repeated) |

### Termination states

| State | Type | Meaning |
| --- | --- | --- |
| `OrderConfirmed` | Succeed | paid, inventory committed, persisted |
| `DuplicateOrderIgnored` | Succeed | the orderId already exists; nothing charged or deducted |
| `OrderRejected` | Fail | business rejection. Error name = rule, e.g. `OrderRejected.CUSTOMER_BLOCKED`, `OrderRejected.PAYMENT_DECLINED` |
| `OrderProcessingFailed` | Fail | technical failure after retries. Error name = original error, e.g. `OrderProcessingFailed.InvalidOrderStateError` |

Rejected orders end in a **Fail** state on purpose. In the console and in the CloudWatch
`ExecutionsFailed` metric you can see immediately that the order did not go through, and the error
name says which rule stopped it. The order itself is still persisted as `REJECTED` (see §9, A4).

## 4. Scheduled reporting workflow

Definition: [statemachines/order-reporting.asl.json](statemachines/order-reporting.asl.json).

```mermaid
flowchart LR
    S{{EventBridge Scheduler<br/>input: scheduledTime, periodMinutes}} --> W[WaitForLateWrites<br/><i>Wait 30 s</i>]
    W --> A[AggregateOrders<br/><i>Lambda: Query GSI</i>]
    A --> P[StoreReportInS3<br/><i>S3 PutObject integration</i>]
    P --> OK([ReportStored])
    A -. error after retries .-> F([ReportGenerationFailed])
    P -. error after retries .-> F
```

* **Reporting period:** each run reports the period `[scheduledTime − periodMinutes, scheduledTime)`
  (scheduledTime truncated to the minute), based on `processedAt`, the time an order reached its
  final status. EventBridge Scheduler supplies its own `<aws.scheduler.scheduled-time>`. Periods
  of consecutive runs are therefore back to back, with **no gap and no overlap**. A late or retried
  run reports exactly the same period.
* **Why the 30 s wait:** an order finalized in the last second of the period may not be visible yet when
  the schedule fires (the write is in flight and the index is eventually consistent). Waiting longer
  than the finalize-order timeout (15 s) makes sure it is counted.
* **Demo:** `rate(5 minutes)` with 5-minute periods. **Production assumption:** `cron(0 23 * * ? *)`
  in `Europe/Istanbul` with `report_period_minutes = 1440` (every night at 23:00, covering the last
  24 hours). Only two Terraform variables change ([terraform.example.tfvars](infra/terraform.example.tfvars)).
* **Report content** (`reports/YYYY/MM/DD/order-summary_<start>_<end>.json`): total processed,
  successful, rejected, failed (technical) orders, total revenue, average order value, units sold,
  rejections by reason, period, trigger information and `generatedAt`. This is the real report of the test run (T11):

```json
{
  "reportType": "ORDER_SUMMARY",
  "generatedAt": "2026-12-27T10:40:20.643227Z",
  "period": {
    "start": "2026-12-27T10:34:00.000000Z",
    "end": "2026-12-27T10:39:00.000000Z",
    "endExclusive": true,
    "lengthMinutes": 5,
    "basis": "processedAt (time the order reached its final status), UTC"
  },
  "trigger": {
    "type": "SCHEDULED",
    "scheduledTime": "2026-12-27T10:39:25Z",
    "scheduleArn": "arn:aws:scheduler:eu-central-1:<account-id>:schedule/default/se4458-orders-order-report",
    "schedulerExecutionId": "a26b30ea-dddf-4900-9b9e-f448f990c468"
  },
  "summary": {
    "totalProcessedOrders": 14,
    "successfulOrders": 7,
    "rejectedOrders": 7,
    "failedOrders": 0,
    "totalRevenue": 1906.37,
    "averageOrderValue": 272.34,
    "unitsSold": 15,
    "currency": "USD"
  },
  "rejectionsByReason": {
    "CUSTOMER_BLOCKED": 1,
    "INSUFFICIENT_STOCK": 2,
    "INVALID_ORDER": 2,
    "PAYMENT_DECLINED": 1,
    "PAYMENT_UNAVAILABLE": 1
  },
  "noOrdersInPeriod": false
}
```

* **No orders in the period:** a report is still written with zeros and `"noOrdersInPeriod": true`.
  An empty report shows that the job ran; a missing report would look like a failed job.

## 5. Standard vs Express workflows

Both workflows are **Standard**.

| Criterion | Order processing | Reporting |
| --- | --- | --- |
| Execution semantics | Standard runs each step **exactly once** per execution. Express (asynchronous) is **at-least-once**, so a payment step could run twice. Our steps are idempotent anyway, but exactly-once is the safe default for a workflow that moves money. | Exactly-once avoids duplicate report runs (they would be harmless, since the key is deterministic). |
| Duration | A normal order took 1.1–1.4 s on AWS with warm Lambdas and 6–12 s with cold starts. Payment retries with backoff can add 15 s. Both types allow that; Standard also allows waiting longer (e.g. a future manual-review step) for up to a year. | About 35 s, mostly the 30 s wait. |
| Auditability / debugging | Full visual event history for 90 days: which state failed, each retry, inputs and outputs. The assignment asks us to identify the failed operation, and in a real business order and payment disputes need this audit trail. | Each nightly run's history is kept. |
| Volume and cost | ~20 state transitions per order ≈ $0.0005 per order. Fine for normal load. At campaign peaks (100k orders/h) this becomes the largest cost (see §12). | 4 transitions per run: free at 1 run/day, cents at every 5 minutes. |

Trade-off: at sustained very high volume, Express is about 12× cheaper per order (§12). Because every
step is already idempotent (conditional writes, payment record), the order workflow could move to
Express. Another option is the common hybrid: a Standard parent for payment, with the read-only
checks (Parallel/Map) in an Express child workflow. We kept Standard because the visible execution
history and exactly-once payment step matter more here than the per-transition cost.

## 6. Database design and selection

**DynamoDB, on-demand**, three tables. Full model, access patterns and example items:
[database/data-model.md](database/data-model.md).

| Table | Key | Content |
| --- | --- | --- |
| customers | `customerId` | name, e-mail, **eligibility status** (`ACTIVE` / `BLOCKED`) |
| products | `productId` | name, **unit price**, **availableQuantity**, reservedQuantity, soldQuantity |
| orders | `orderId` + `sk` | `ORDER` header (status, amounts, timestamps), `ITEM#<productId>` (quantity, **unit price at purchase**), `PAYMENT` (idempotency record) |

GSI `processedDate-processedAt-index` (sparse) serves the reporting query without a table scan.

Why DynamoDB and not RDS:

1. **It fits the access patterns.** Every operation is a key lookup or a single-partition query
   (§ access patterns). No joins or ad-hoc queries are needed on the hot path.
2. **The required guarantees are built in.** Conditional writes give the idempotency gate and the
   "never oversell" rule. `TransactWriteItems` gives all-or-nothing reservation/commit/release
   across the order and many products (up to 100 actions).
3. **It scales with Lambda concurrency.** DynamoDB is accessed over HTTPS with no connections to
   manage. RDS has a fixed connection limit (e.g. ~80–100 for a small instance). Hundreds of
   concurrent Lambdas would exhaust it unless we added RDS Proxy (extra cost, VPC, NAT/endpoints).
   On-demand DynamoDB absorbs spikes automatically and serves up to thousands of writes per second
   per partition.
4. **Cost and operations.** Pay per request, no instance running 24/7, no VPC, no patching. An idle
   RDS `db.t4g.micro` alone costs ~$12–15/month.

With more concurrent Lambda invocations, each order touches different items (its own `orderId`
partition). Load spreads across partitions and on-demand capacity adapts. Contention happens only
on a few very popular products. Writes to the same item are serialised, and a transaction that
collides returns `TransactionConflict`. We raise it as `TransientError` and Step Functions retries
it with jitter (see Q5 in §13).

## 7. Event-driven and scheduled triggers

**Event rule** ([eventbridge/order-file-uploaded.pattern.json](eventbridge/order-file-uploaded.pattern.json),
deployed by [infra/eventbridge.tf](infra/eventbridge.tf)):

```json
{
  "source": ["aws.s3"],
  "detail-type": ["Object Created"],
  "detail": {
    "bucket": { "name": ["<order bucket>"] },
    "object": { "key": [{ "wildcard": "incoming/*.json" }] }
  }
}
```

* The S3 bucket has *EventBridge notifications* enabled, so S3 emits an event for every object.
* The rule matches only **new objects** (`Object Created`, not deletions) in **this bucket** whose
  key is under **`incoming/`** and ends with **`.json`**. Folder placeholders, other file types,
  the notification outbox and reports are ignored. Since every object the workflow writes is
  outside `incoming/`, a recursive loop is impossible.
* Target: the order state machine (role with `states:StartExecution` on that ARN only), retry
  policy 24 h / 185 attempts, and an **SQS dead-letter queue** for events that still cannot be
  delivered. No order is silently lost.

**Scheduler** ([eventbridge/report-schedule.json](eventbridge/report-schedule.json)): expression
`rate(5 minutes)` (demo), time zone `Europe/Istanbul`, flexible window OFF, retry 3 times within 1 h,
input `{"scheduledTime": "<aws.scheduler.scheduled-time>", "periodMinutes": 5, ...}`. Terraform reads
this JSON file, so the submitted configuration is exactly what is deployed. Set
`report_schedule_enabled = false` to pause it.

## 8. Monitoring and failure handling

* **Step Functions console:** graph view with the failed state in red, the full event history (each
  `TaskFailed` + retry), inputs/outputs and the error name on the Fail state.
* **CloudWatch Logs:** execution logs (`/aws/vendedlogs/states/...`, level ALL for the demo) and one
  structured JSON log line per business event from every Lambda (`order_registered`,
  `payment_temporarily_failed`, `payment_captured`, `inventory_reservation_failed`,
  `duplicate_order_ignored`, ...). Logs Insights can filter on `orderId`.
* **CloudWatch dashboard** `se4458-orders-dashboard`: executions started/succeeded/failed for both
  workflows, Lambda errors and p95 duration, DynamoDB write units and throttles, the DLQ depth and a
  log table of recent order events.
* **X-Ray** tracing is enabled on both state machines and all Lambdas (service map, latency per step).

How each kind of failure is handled and where to see it:

| Failure | Detected by | Handling | Visible as |
| --- | --- | --- | --- |
| Throttling / Lambda service error | Retry rule | backoff + jitter, then Catch | `TaskFailed` events followed by success |
| Payment provider temporarily down | `PaymentGatewayTemporaryError` | 3 retries; then reject + release stock | T06 / T14 event history, `attempts` in payment record |
| Payment declined | `PaymentDeclinedError` | no retry, reject + release stock | `OrderRejected.PAYMENT_DECLINED` |
| Last unit taken by a concurrent order | conditional write in the transaction | Choice → reject `INSUFFICIENT_STOCK` | `WasStockReserved` → `RejectOrder` |
| Confirmation fails after payment | Catch on ConfirmOrder | refund (compensation) + status FAILED + stock released | `OrderProcessingFailed.<error>`, payment `REFUNDED` |
| Notification fails | Catch on NotifyCustomer | record `notificationStatus = FAILED`, order stays CONFIRMED | `RecordNotificationFailure` state |
| Event cannot start the workflow | EventBridge retry policy | message kept in SQS DLQ for 14 days | dashboard DLQ widget |

## 9. Business assumptions and design decisions

Each decision lists the **scenario**, the **decision**, the **reason**, **where it is implemented**
and **limitations**.

**A1 – What is a valid order?**
* *Scenario:* the assignment gives one sample and no rules.
* *Decision:* a JSON object (≤ 64 KB) with `orderId` matching `ORD-…`, `customerId` matching `CUST-…`, 1–25 items, each with a well-formed `productId` (unique within the order) and an integer quantity 1–100, `paymentMethod` ∈ {CREDIT_CARD, DEBIT_CARD, PAYPAL}, `deliveryType` ∈ {STANDARD, EXPRESS}. Enum values are case-insensitive. Unknown extra fields are ignored. **Prices, totals or discounts sent by the client are ignored**; all amounts come from the database. Whether the customer and products exist is checked later against the database, not during validation.
* *Reason:* catch malformed input before any side effect. The 25-item limit keeps one reservation within one DynamoDB transaction (1 + 2×items ≤ 100 actions). Duplicate product lines would make two transaction actions hit the same item, which DynamoDB forbids.
* *Implementation:* `order_validator.py`. Only values that pass their rule are copied into the order, so a malformed value never reaches the workflow or the database.
* *Limitation:* duplicate lines are rejected rather than merged. Larger B2B orders would need splitting.

**A2 – Unreadable files.**
* *Scenario:* a file that is not JSON has no orderId.
* *Decision:* store the rejection under a deterministic surrogate id `UNIDENTIFIED-<hash(bucket/key/etag)>`.
* *Reason:* every processing result must be persisted. Determinism makes a redelivered S3 event a duplicate instead of a second rejection.
* *Implementation:* `order_intake_service.py`.
* *Limitation:* no customer to notify, so the notification is `SKIPPED`.

**A3 – How are duplicates identified?**
* *Scenario:* S3/EventBridge deliver at least once; clients re-upload files.
* *Decision:* **orderId is the idempotency key.** `register-order` does a conditional put (`attribute_not_exists(orderId)`) before any side effect. A second submission (same file again, a different file name, or a concurrent execution) ends in `DuplicateOrderIgnored`. The header records `duplicateSubmissions`, and `samePayload` tells whether the content differed. A Step Functions retry of the same execution is recognised by the stored `executionArn` and is not treated as a duplicate.
* *Reason:* the conditional put is atomic, so even simultaneous duplicates register only once. Payment and stock are never touched twice. As further safety layers, the payment record makes charges idempotent and finalize-order never changes a final order.
* *Implementation:* `order_registration_service.py`, `IsDuplicateSubmission`.
* *Limitation:* a corrected re-submission must use a new orderId. Content differences are only reported (`samePayload: false`), not merged.

**A4 – Rejection vs failure, and termination states.**
* *Decision:* business rule outcomes are `REJECTED` with a `rejectionCode` (`INVALID_ORDER`, `CUSTOMER_BLOCKED`, `CUSTOMER_NOT_FOUND`, `PRODUCT_NOT_FOUND`, `INSUFFICIENT_STOCK`, `PAYMENT_DECLINED`, `PAYMENT_UNAVAILABLE`). Technical failures after retries are `FAILED`. Both end in a Fail state whose error name identifies the cause.
* *Reason:* the report counts them separately, and an operator immediately sees whether a customer or the system caused the problem.
* *Limitation:* the `ExecutionsFailed` metric includes business rejections; an alarm for technical failures should filter on the `OrderProcessingFailed.*` error name.

**A5 – When is inventory updated?**
* *Decision:* **reserve, then commit.** After pricing, one transaction moves the quantity from `availableQuantity` to `reservedQuantity` for **all** lines, only if `availableQuantity >= q` for each. After successful payment, `ConfirmOrder` commits (`reservedQuantity -= q`, `soldQuantity += q`) in the same transaction that sets the order CONFIRMED. On rejection or failure the reservation is released in the same transaction that sets the final status.
* *Reason:* no customer is charged for stock that is already gone, stock can never go negative, and a multi-item order never holds a partial reservation. The net effect matches the requirement: **only successful orders reduce inventory**.
* *Implementation:* `inventory_reservation_service.py`, `order_finalization_service.py`, `repositories/inventory.py`.
* *Limitation:* stock is held for the few seconds of payment; a crash between steps is covered by MarkOrderFailed, which releases it.

**A6 – Pricing rules.**
* *Decision:* subtotal from database prices. The 10 % discount applies when the **subtotal (products only) is strictly above $500**. The $15 express charge is added after the discount and is not discounted. Standard delivery is free. Money is calculated with `Decimal` and rounded half-up to cents. Currency is USD.
* *Reason:* "order amount above $500" is read as the product value. Discounting the delivery fee would make shipping cheaper for big orders, which is not what a delivery charge means.
* *Implementation:* `pricing_service.py` (thresholds are environment variables).

**A7 – Historical prices.**
* *Decision:* the unit price quoted by `check-product` is copied into each `ITEM#` record (`unitPrice`, `lineTotal`), and the totals are stored on the header at reservation time. Price changes affect only new orders.
* *Implementation:* `repositories/inventory.py` (same transaction as the reservation); proven by T10.
* *Limitation:* if the price changes in the ~1 s between the check and the reservation, the customer gets the quoted (older) price. This is a deliberate "price locked at quote" rule.

**A8 – Temporary vs permanent payment failures.**
* *Decision:* the simulated provider raises `PaymentGatewayTemporaryError` (timeout/unavailable → retried 3 times with 2/4/8 s backoff and jitter) or `PaymentDeclinedError` (declined/insufficient funds → never retried). The outcome is chosen by an optional `paymentToken` in the order, similar to the test card tokens of real providers: `tok_temporary_failure` fails twice, then succeeds; `tok_gateway_down` always fails temporarily; `tok_declined` and `tok_insufficient_funds` are declined. When retries run out, nothing was captured, so the order is rejected (`PAYMENT_UNAVAILABLE`) and the stock released.
* *Implementation:* `payment_gateway.py` (simulated provider), `payment_service.py` and the Retry/Catch rules of `ProcessPayment`.
* *Limitation:* with a real provider, a timeout can mean "unknown outcome". The fix is to query the provider by idempotency key before deciding. Our payment record (orderId as key) is the hook for that.

**A9 – Payment succeeds but a later step fails.**
* *Decision:* ConfirmOrder is retried 5 times (it is idempotent). If it still fails, a **saga compensation** runs: `RefundPayment` (idempotent; refuses to refund an order that did become CONFIRMED, in case only the response was lost), then `MarkOrderFailed` (status FAILED, stock released). If the refund itself fails, the order is FAILED and the payment stays CAPTURED for manual reconciliation; the execution error names the step.
* *Implementation:* Catch on `ConfirmOrder` / `ProcessPayment`; `PaymentService.refund`.

**A10 – Notification failure.**
* *Decision:* notification runs **after** the result is persisted. It is retried twice for transient errors. A failure is caught and recorded (`notificationStatus = FAILED`, `notificationError`) by a direct DynamoDB integration. The order stays CONFIRMED, and no step before it is repeated, so **payment is never repeated**. A customer without an e-mail address (`CUST-104`) triggers this path (T12). The notification key `notifications/<orderId>/<status>.json` is deterministic, so a retry overwrites instead of sending twice.
* *Limitation:* failed notifications are not re-sent automatically; a follow-up job could query `notificationStatus = FAILED`.

**A11 – Concurrent access to the same product.**
* *Decision:* the availability check is an early, cheap filter. The guarantee is the conditional update `availableQuantity >= q` inside the reservation transaction, which DynamoDB serialises per item. For the last unit, exactly one transaction commits; the other is cancelled and that order is rejected with `INSUFFICIENT_STOCK` (T13). `TransactionConflict` (two transactions touching the same item at the same moment) is retried.
* *Limitation:* a single extremely hot item is limited to ~1,000 writes/s (see Q4).

**A12 – Reporting period, time zone and empty periods.**
* *Decision:* see §4. Periods are `[scheduledTime − period, scheduledTime)` in UTC, based on `processedAt`. The production schedule is 23:00 Europe/Istanbul. Empty periods produce a zero report. "Processed" means reached a final status: total = successful + rejected + failed. Revenue = sum of `totalAmount` (including delivery charges) of CONFIRMED orders. Duplicate submissions are not orders and are not counted.

**A13 – Customer eligibility.**
* *Decision:* only `status = ACTIVE` is eligible. `BLOCKED` (or any other status) and unknown customers are rejected (`CUSTOMER_BLOCKED` / `CUSTOMER_NOT_FOUND`).

**A14 – Single currency and region.**
* *Decision:* USD only, one region, no taxes. Delivery address and shipping are out of scope.

**A15 – Who may change an order?**
* *Scenario:* a duplicate submission fails technically (e.g. at registration) and its workflow goes to `MarkOrderFailed` with the orderId of an order that another execution is processing.
* *Decision:* only the execution that registered the order (`executionArn`) may reserve stock for it or finalize it. Any other execution gets `InvalidOrderStateError` and ends in `OrderProcessingFailed`; the original order is not touched. Also, a payment must equal the stored order total and the order must be in `PENDING_PAYMENT`.
* *Reason:* otherwise a failing duplicate could close a healthy order and release its stock.
* *Implementation:* `order_finalization_service.py`, `inventory_reservation_service.py`, `payment_service.py`.

## 10. Test scenarios and results

Inputs are in [test-data/orders/](test-data/orders/). Two levels of testing:

1. **On AWS (evidence for grading):** `scripts/run_scenarios.py` uploads each file to
   `s3://<bucket>/incoming/`, lets EventBridge start the workflow, waits for the execution and
   checks the database. Results with execution ARNs, state paths and retry counts:
   **[docs/test-results/RESULTS.md](docs/test-results/RESULTS.md)** and
   [results.json](docs/test-results/results.json). Last run: 2026-12-27, **16 of 16 passed**.
2. **Locally / in CI (no AWS account):** 153 pytest tests. They cover the business services alone (with
   fakes), the layering rules (§2), every function against moto, the same scenarios through a Python mirror of the state machine
   ([tests/workflow_sim.py](tests/workflow_sim.py)), and static checks of the ASL, the EventBridge
   pattern and the scheduler configuration (every transition target exists, every state is
   reachable, every error name in the ASL exists as an exception class, the rule matches only
   `incoming/*.json`).

| Test | Scenario | Input | Expected result | How it is verified |
| --- | --- | --- | --- | --- |
| T1 | Valid order | `T01-valid-order.json` (sample order) | CONFIRMED, total **154.90** (139.90 + 15 express), persisted | header, items, payment in DynamoDB |
| T2 | Invalid order | `T02-invalid-order.json` (quantity 0, "two", CASH, no deliveryType) | REJECTED `INVALID_ORDER`, reasons listed | `OrderRejected.INVALID_ORDER` |
| T2b | Malformed JSON (extra) | `T02b-malformed.json` | REJECTED under `UNIDENTIFIED-…` | DB record |
| T3 | Insufficient availability | `T03-insufficient-stock.json` (60 × P300, stock 50) | REJECTED `INSUFFICIENT_STOCK`, stock unchanged | product item |
| T4 | Blocked customer | `T04-blocked-customer.json` (CUST-103) | REJECTED `CUSTOMER_BLOCKED`, no payment record | |
| T5 | Multiple products | `T05-multiple-products.json` (3 lines) | Map runs 3×; subtotal 1028.98, discount 102.90, total **926.08**; 3 item records | execution history + DB |
| T6 | Temporary payment failure | `T06-temporary-payment-failure.json` (`tok_temporary_failure`) | 2 failed attempts retried, captured on attempt 3, CONFIRMED | history (`TaskFailed` ×2), `attempts = 3` |
| T7 | Permanent payment failure | `T07-permanent-payment-failure.json` (`tok_declined`) | not retried, REJECTED `PAYMENT_DECLINED`, reservation released | `attempts = 1`, stock back |
| T8 | Duplicate submission | T01 uploaded again + `T08-duplicate-submission.json` | both `DuplicateOrderIgnored`; still 1 payment attempt, stock unchanged | `duplicateSubmissions = 2` |
| T9 | Inventory update | `T09-inventory-update.json` (3 × P400) | available −3, reserved 0, sold +3 | product before/after |
| T10 | Price change after completion | P400 price 45.50 → 59.99, then `T10-order-after-price-change.json` | ORD-9001 stays **136.50** (unit 45.50); new order uses 59.99 | order items |
| T11 | Scheduled workflow | EventBridge Scheduler | report with totals appears in `s3://…/reports/` without manual action | S3 object + reporting executions |
| T12 | Notification failure (extra) | `T12-notification-failure.json` (customer without e-mail) | CONFIRMED, `notificationStatus = FAILED`, payment attempted once | |
| T13 | Last unit, two orders at once (extra) | `T13a` + `T13b` uploaded together (P600 stock 1) | one CONFIRMED, one REJECTED, stock 0 (never negative) | |
| T14 | Payment provider down (extra) | `T14-payment-gateway-down.json` | 4 attempts, REJECTED `PAYMENT_UNAVAILABLE`, stock released | |
| F1 | Non-order file (extra) | `F1-not-an-order.txt` | **no** execution; `TestEventPattern` false for `.txt`, `notifications/`, `reports/` | EventBridge API |

```powershell
pip install -r requirements-dev.txt
pytest                      # 153 tests, ~30 s, no AWS needed
```

## 11. Deployment and configuration

Prerequisites: AWS account and AWS CLI v2 logged in (`aws login` or `aws configure sso`),
Terraform ≥ 1.6, Python 3.12+. Nothing secret is stored in the repository: no keys, passwords or
account ids (state files and `*.tfvars` are git-ignored).

```powershell
pip install -r requirements-dev.txt

# 1. infrastructure (S3, DynamoDB, 10 Lambdas + layer, 2 state machines, EventBridge rule, Scheduler, dashboard)
copy infra\terraform.example.tfvars infra\terraform.tfvars   # optional: alert_email for the budget
terraform -chdir=infra init
terraform -chdir=infra apply

# 2. sample data (customers and products)
python scripts/seed_data.py

# 3. submit an order exactly as a client would: upload the file
$bucket = terraform -chdir=infra output -raw order_bucket
aws s3 cp test-data/orders/T01-valid-order.json "s3://$bucket/incoming/T01-valid-order.json"

# 4. all scenarios + evidence (docs/test-results/)
python scripts/seed_data.py --reset
python scripts/run_scenarios.py          # ~2 min + up to 6 min for the next scheduled report
```

`terraform -chdir=infra output console_links` prints direct console links (both workflows,
dashboard, bucket, tables).

Configuration (Terraform variables): `report_schedule_expression`, `report_period_minutes`,
`report_schedule_timezone`, `report_schedule_enabled`, `payment_temporary_failures`,
`sfn_log_level`, `log_retention_days`, `alert_email`, `monthly_budget_usd`. Lambda settings
(discount threshold/rate, delivery fees) are environment variables set in
[infra/lambda.tf](infra/lambda.tf).

**After grading / recording:** stop the schedule and remove everything:

```powershell
terraform -chdir=infra apply -var report_schedule_enabled=false   # pause reports only
terraform -chdir=infra destroy                                     # delete all resources (bucket included)
```

## 12. Cost analysis (AWS vs Azure)

The instructor noted that Step Functions, Lambda and EventBridge cause a small cost and that Azure
Logic Apps/Functions are an alternative for students with Azure credit. Below are the numbers
behind our choice to stay on AWS. Prices are the public on-demand list prices
(eu-central-1, rounded, USD; check the current values in the
[AWS Pricing Calculator](https://calculator.aws/)). Sources:
[Step Functions](https://aws.amazon.com/step-functions/pricing/),
[Lambda](https://aws.amazon.com/lambda/pricing/),
[DynamoDB](https://aws.amazon.com/dynamodb/pricing/on-demand/),
[EventBridge](https://aws.amazon.com/eventbridge/pricing/),
[S3](https://aws.amazon.com/s3/pricing/),
[Logic Apps](https://azure.microsoft.com/pricing/details/logic-apps/).

### Unit prices used

| Service | Price | Monthly always-free allowance |
| --- | --- | --- |
| Step Functions Standard | ≈ $0.025 per 1,000 state transitions (retries count) | 4,000 transitions |
| Step Functions Express (for comparison) | $1.00 per 1M executions + ≈ $0.0000167 per GB-second | – |
| Lambda (arm64) | $0.20 per 1M requests + ≈ $0.0000133 per GB-second | 1M requests + 400,000 GB-s |
| DynamoDB on-demand | ≈ $0.76 per 1M write units, ≈ $0.15 per 1M read units (transactional = 2×); storage ≈ $0.31/GB | 25 GB storage |
| EventBridge | S3 → default bus events: no charge; Scheduler $1.00 per 1M invocations | Scheduler: 14M invocations |
| S3 | ≈ $0.0054 per 1,000 PUT, ≈ $0.00043 per 1,000 GET, ≈ $0.0245/GB-month | – |
| SQS (DLQ) | $0.40 per 1M requests | 1M requests |
| CloudWatch | Logs ≈ $0.63/GB ingested; 3 dashboards and 10 alarms free; X-Ray 100k traces free | 5 GB logs |

### Cost of this assignment (demo)

Assumptions: about 100 order executions in total (scenario runs and rehearsals, ~20 transitions
each), the 5-minute report schedule running for 24 h (288 runs × 4 transitions), ~30 KB of logs per
execution.

| Item | Usage | Cost |
| --- | --- | --- |
| Step Functions | 2,000 + 1,152 ≈ 3,200 transitions | $0.00 (within 4,000 free) |
| Lambda | ~1,500 invocations, ~200 GB-s | $0.00 (free tier) |
| DynamoDB | ~3,000 WRU, ~1,500 RRU, < 1 MB stored | < $0.01 |
| S3 | ~500 PUT/GET, a few MB | < $0.01 |
| EventBridge rule + Scheduler | ~100 events, 288 invocations | $0.00 |
| CloudWatch Logs / X-Ray / dashboard | ~15 MB, < 1,000 traces, 1 dashboard | $0.00 (free tier) |
| **Total** | | **≈ $0.00 – $0.05** |

Risk if forgotten: the 5-minute schedule alone is 8,640 runs/month ≈ 35,000 transitions ≈ **$0.77/month**.
Everything else is pay-per-use and costs nothing when idle (no instances, no NAT gateway, no RDS).
Safeguards: `report_schedule_enabled=false`, `terraform destroy`, an optional $5 budget alert e-mail,
and 14-day log retention.

### Production estimate (100,000 orders per hour peak)

Per order (2–3 items): ~20 transitions, ~11 Lambda invocations (~0.4 GB-s), ~23 WRU + ~11 RRU, 3 S3 requests.

| Component | Per order | Per 100k orders (1 peak hour) | Share |
| --- | --- | --- | --- |
| Step Functions Standard | $0.000500 | **$50.00** | ~92 % |
| Lambda | $0.000008 | $0.80 | 1.5 % |
| DynamoDB | $0.000019 | $1.90 | 3.5 % |
| S3 (order PUT, GET, notification PUT) | $0.000011 | $1.10 | 2 % |
| CloudWatch Logs (level ERROR in production) | ~$0.000001 | $0.10 | – |
| **Total (Standard)** | **≈ $0.00054** | **≈ $54** | |
| Order workflow as **Express** instead | ≈ $0.000004 (orchestration) | ≈ $0.40 (+ $3.90 rest) ≈ **$4.30** | |

Conclusions: (1) the orchestration price is the only significant cost driver. (2) At campaign scale,
moving the idempotent order workflow to Express (or Standard parent + Express children) cuts the
cost by about 12× (§5). (3) The storage, compute and event layers stay cheap because they are
pay-per-request.

### Azure alternative

| AWS | Azure equivalent | Price model |
| --- | --- | --- |
| Step Functions Standard | Logic Apps **Consumption** | per action execution (built-in ≈ $0.000025, standard connector ≈ $0.000125), first 4,000 actions free |
| Lambda | Azure Functions (Consumption / Flex Consumption) | per execution + GB-s, 1M executions + 400,000 GB-s free |
| EventBridge rule | Event Grid (Blob Created events) | first 100k operations free, then ≈ $0.60 per 1M |
| EventBridge Scheduler | Logic Apps Recurrence trigger / timer-triggered Function | per action / execution |
| DynamoDB | Cosmos DB serverless (or Table Storage) | per Request Unit (≈ $0.25 per 1M RU) |
| S3 | Blob Storage | per GB + operations |

* For the demo both clouds cost **about zero** (everything fits in the free allowances), so the
  Azure credit would not save anything noticeable.
* Per order at scale, a Logic Apps Consumption workflow with ~20 actions costs about the same as
  Step Functions Standard (≈ $0.0005, 20 × $0.000025). Managed connectors (e.g. the Cosmos DB
  connector) cost 5× more per call. Logic Apps Standard (single-tenant) has a fixed hourly price
  instead.
* We stayed on **AWS** because the assignment specifies AWS deliverables: Amazon States Language
  definitions, EventBridge rule and Scheduler configuration, DynamoDB/RDS, and a demo on AWS. The
  AWS cost of this project is effectively $0 and is protected by the budget alert and the teardown
  steps above.

## 13. Architecture and scalability questions

**Q1. Workflow selection: why Standard or Express?**
Both are Standard (detailed in §5). Volume: normal traffic (thousands of orders a day) costs a few
dollars a day in transitions. Duration: an order takes seconds, but payment retries with backoff
take longer. Both types allow this; Standard also allows long waits. Reliability: the payment step
should run exactly once per execution (Express async is at-least-once), and every execution has a
90-day visual audit history, which we use to show which operation failed. Cost: at 100k orders/hour
Standard costs ~$50/hour vs ~$4/hour for Express (§12). Since all our steps are idempotent, switching
the order workflow to Express (or a Standard + Express hybrid) is the planned cost optimisation for
peak campaigns.

**Q2. Database selection: why DynamoDB, and how does it handle more concurrent Lambdas?**
See §6. Everything is key-based. Conditional writes and transactions give idempotency and the
no-oversell guarantee directly. There are no connections to manage, so 1,000 concurrent Lambdas
simply means 1,000 concurrent HTTPS requests, spread over partitions by `orderId`. On-demand mode
adapts to traffic (a new table handles up to ~4,000 writes/s right away, then scales further as
partitions split). The limits are per item/partition: ~1,000 WCU/s for one product, discussed in
Q4. RDS would need RDS Proxy and VPC networking to survive that concurrency.

**Q3. Parallel processing: which operations run in parallel and which must be sequential?**
* *Parallel:* customer eligibility ∥ product availability (Parallel state). They are independent,
  since both only need the validated order. Within product availability, every order line is
  checked in parallel (Map, up to 5 at a time).
* *Sequential, because of data or business dependencies:* validate → register (needs the orderId;
  must precede side effects) → checks → **evaluate** (needs both branches) → calculate total (needs
  the prices from the Map) → reserve (needs final lines/amount; must precede payment so nobody pays
  for missing stock) → payment (needs the total and a reservation) → confirm + commit inventory or
  reject + release (needs the payment outcome) → notify (needs the persisted outcome; must come last
  so a failure cannot affect the order) → route to a terminal state.
* Confirmation and inventory commit are deliberately **not** parallel: they are one atomic
  transaction, so the order can never be CONFIRMED with uncommitted stock or the other way round.

**Q4. Scalability: 100,000 order files in one hour?**
That is ~28 orders/s on average, with bursts much higher. Bottlenecks in the current design:
1. **Step Functions StartExecution** (EventBridge target): a regional throttle (a token bucket with
   a refill rate of a few hundred per second in large regions). Bursts can be throttled.
   EventBridge retries for 24 h and then uses our DLQ, so nothing is lost, but latency grows.
   State transitions also have an account limit (thousands per second); each order needs ~20.
2. **Lambda concurrency:** ~11 invocations per order × ~0.15 s ≈ 50 concurrent executions at
   average load. Fine against the default 1,000 limit, but new accounts can have a much lower limit
   and need an increase. Bursts multiply this.
3. **Hot products:** a promotion product appearing in thousands of orders gets all reservations on
   one DynamoDB item (~1,000 writes/s per partition), plus `TransactionConflict` retries. Mitigation:
   split the stock of hot items into N "buckets" (P100#1…P100#N) and reserve from a random one.
4. **Cost:** ~$50 of Standard transitions for that hour (Q1 / §12).

**How SQS would help:** put an SQS queue between EventBridge and the workflow
(S3 → EventBridge → **SQS** → EventBridge Pipe or a small Lambda → `StartExecution`). The queue
**buffers the spike** durably. The consumer starts workflows at a **controlled rate** (Pipe/Lambda
batch size and maximum concurrency) below the Step Functions and Lambda limits, so nothing is
throttled or dropped. Failed starts return to the queue automatically and go to a DLQ after N
receives. Producers (uploads) and consumers are decoupled. Queue depth
(`ApproximateNumberOfMessagesVisible`) gives a clear metric for autoscaling and alarms, and FIFO
queues with a message group per customer could even enforce ordering where needed. Today we already
use an SQS DLQ for undeliverable events; the improvement would be a buffer queue in front of the
workflow.

**Q5. Data consistency and reliability.**
* *Two customers buy the last unit at the same time:* both may pass the read-only availability
  check. Then both reservation transactions contain `availableQuantity >= 1` on the same item.
  DynamoDB applies them one after the other: the first commits (stock 1 → 0), and the second is
  cancelled with `ConditionalCheckFailed`. `reserve-inventory` returns `reserved: false`, and
  `WasStockReserved` rejects that order with `INSUFFICIENT_STOCK` **before any payment**. If both
  transactions touch the item at the exact same instant, DynamoDB returns `TransactionConflict`,
  which we retry with jitter, giving the same outcome. Stock can never go negative (proven by T13).
* *Payment succeeds but a later operation fails:* the later steps are idempotent and retried first
  (5 attempts). If confirmation still fails, the workflow runs a **compensating transaction**
  (saga): refund the payment (idempotent, and refuses if the order did get confirmed), mark the
  order FAILED and release the reserved stock, then notify the customer. If the notification fails
  after a successful payment, nothing is undone or repeated; only the notification status becomes
  FAILED. A production system would also route `REFUND`-failed cases to a manual reconciliation
  queue (SQS + alarm).

## 14. Known limitations

* Payment and e-mail are simulated (allowed by the assignment). The decision is driven by
  `paymentToken`, and "e-mails" are JSON files in `s3://…/notifications/`.
* orderId is the only duplicate key: a corrected order needs a new orderId. Content differences
  are reported, not merged.
* Failed notifications are recorded but not re-sent automatically.
* Business rejections end in a Fail state, so the generic `ExecutionsFailed` metric mixes them
  with technical failures. Alarms should use the error name (`OrderProcessingFailed.*`).
* Lambda `Errors` metrics include the deliberately raised payment exceptions (they are how Retry
  and Catch tell failure types apart).
* The report aggregates in a single Lambda invocation. That is fine for a day (≈ 100k–1M orders
  ≈ seconds to a minute of paginated queries), but huge periods would need pre-aggregated counters
  (DynamoDB Streams) or a Distributed Map.
* One currency (USD), no taxes, no partial shipments or back-orders: an order is accepted
  completely or rejected.
* Order files above 64 KB or with more than 25 lines are rejected (DynamoDB transaction and Step
  Functions payload limits).
* Production hardening not implemented: SQS buffer (Q4), hot-item sharding, Express for peaks,
  KMS customer-managed keys, S3 versioning/Object Lock for incoming files.

## 15. Repository layout

```text
src/
  functions/<name>/          one directory per Lambda function (10):
    <name>.py                  handler
    *_service.py               business service (plus order_validator.py, payment_gateway.py)
  layer/python/orderlib/     Lambda layer:
    ports.py                   interfaces the services depend on
    repositories/              DynamoDB and S3 access
    inputs.py, errors.py, ...  input checks, error types, money, time
statemachines/               order-processing.asl.json, order-reporting.asl.json (ASL, JSONata)
eventbridge/                 order-file-uploaded.pattern.json (rule), report-schedule.json (Scheduler)
database/                    data-model.md, seed/customers.json, seed/products.json
infra/                       Terraform: storage, lambda, stepfunctions, eventbridge, monitoring
scripts/                     seed_data.py, run_scenarios.py
test-data/orders/            sample order files for every scenario
tests/                       services, architecture, functions, scenarios, definitions
docs/test-results/           results of the scenario run on AWS
docs/screenshots/            console screenshots used in the video
```
