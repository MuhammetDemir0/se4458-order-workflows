# DynamoDB data model

Three on-demand tables. The logical entities required by the assignment (Customers, Products,
Orders, Order Items) are all stored; Orders and Order Items share one table as an *item
collection* so that one order can be read with one Query and written atomically in one transaction.

## `<project>-customers`

| Attribute | Type | Notes |
| --- | --- | --- |
| `customerId` (PK) | S | e.g. `CUST-101` |
| `name` | S | |
| `email` | S | empty for `CUST-104` (used by the notification failure test) |
| `status` | S | **eligibility**: `ACTIVE` is eligible; `BLOCKED` (or any other value) is not |
| `statusReason` | S | why the customer is blocked |
| `segment`, `createdAt` | S | informational |

## `<project>-products`

| Attribute | Type | Notes |
| --- | --- | --- |
| `productId` (PK) | S | e.g. `P100` |
| `name`, `category` | S | |
| `unitPrice` | N | current list price (USD, 2 decimals) |
| `availableQuantity` | N | sellable stock. Decreased atomically at reservation (`availableQuantity >= q` condition) |
| `reservedQuantity` | N | reserved by orders waiting for payment |
| `soldQuantity` | N | committed by confirmed orders |
| `updatedAt` | S | |

Invariant (for a product that is only changed by the workflow):
`availableQuantity + reservedQuantity + soldQuantity = initial stock`.

## `<project>-orders` (PK `orderId`, SK `sk`)

| `sk` | Entity | Main attributes |
| --- | --- | --- |
| `ORDER` | order header | `customerId`, `status` (`RECEIVED` → `PENDING_PAYMENT` → `CONFIRMED` / `REJECTED` / `FAILED`), `subtotal`, `discountRate`, `discountAmount`, `deliveryType`, `deliveryCharge`, **`totalAmount`**, `currency`, `totalQuantity`, `paymentMethod`, `paymentStatus`, `paymentId`, `inventoryStatus` (`NONE`/`RESERVED`/`COMMITTED`/`RELEASED`), `notificationStatus` (`PENDING`/`SENT`/`FAILED`/`SKIPPED`), `rejectionCode`, `rejectionReason`, `failureError`, `receivedAt`, **`processedAt`**, `processedDate`, `executionArn` (idempotency owner), `payloadHash`, `sourceBucket`, `sourceKey`, `duplicateSubmissions`, `lastDuplicateAt` |
| `ITEM#<productId>` | order item | `productId`, `productName`, `quantity`, **`unitPrice` at the time of purchase**, `lineTotal` |
| `PAYMENT` | payment / idempotency record | `status` (`PENDING`/`CAPTURED`/`DECLINED`/`REFUNDED`), `amount`, `paymentId`, `attempts`, `lastError`, `declineReason`, `capturedAt`, `refundedAt` |

### Global secondary index `processedDate-processedAt-index`

* PK `processedDate` (`YYYY-MM-DD`, UTC), SK `processedAt` (fixed-width ISO-8601 UTC timestamp).
* **Sparse**: only headers with a final status have `processedDate`, so the index contains
  exactly the processed orders the report needs. Order items, payments and in-flight orders are
  not in it.
* Projection `INCLUDE`: `status`, `totalAmount`, `rejectionCode`, `totalQuantity`, `customerId`.

### Access patterns

| # | Access pattern | Used by | Operation |
| --- | --- | --- | --- |
| 1 | Get customer eligibility | check-customer | `GetItem customers` |
| 2 | Get product price and stock | check-product | `GetItem products` |
| 3 | Register an order once | register-order | `PutItem orders` with `attribute_not_exists(orderId)` |
| 4 | Reserve stock for all lines + store items | reserve-inventory | `TransactWriteItems` (header + N products + N items) |
| 5 | Charge at most once | process-payment | `GetItem`/`UpdateItem` on `sk=PAYMENT`, conditional capture |
| 6 | Read an order with its items | finalize-order | `Query orders` `orderId = :id AND begins_with(sk, 'ITEM#')` |
| 7 | Confirm + commit stock / reject + release stock | finalize-order | `TransactWriteItems` |
| 8 | Orders processed in a period | aggregate-orders | `Query GSI processedDate = :day AND processedAt BETWEEN :start AND :end` (one query per day) |

### Example items (ORD-1001 after confirmation)

```json
{"orderId": "ORD-1001", "sk": "ORDER", "customerId": "CUST-101", "status": "CONFIRMED",
 "subtotal": 139.90, "discountRate": 0, "discountAmount": 0.00, "deliveryType": "EXPRESS",
 "deliveryCharge": 15.00, "totalAmount": 154.90, "currency": "USD", "totalQuantity": 3,
 "paymentStatus": "CAPTURED", "paymentId": "PAY-3F9A1C2B7D4E", "inventoryStatus": "COMMITTED",
 "notificationStatus": "SENT", "processedAt": "2026-12-17T14:02:11.482913Z", "processedDate": "2026-12-17",
 "duplicateSubmissions": 0}
{"orderId": "ORD-1001", "sk": "ITEM#P100", "productName": "Wireless Mouse", "quantity": 2, "unitPrice": 25.00, "lineTotal": 50.00}
{"orderId": "ORD-1001", "sk": "ITEM#P200", "productName": "Mechanical Keyboard", "quantity": 1, "unitPrice": 89.90, "lineTotal": 89.90}
{"orderId": "ORD-1001", "sk": "PAYMENT", "status": "CAPTURED", "amount": 154.90, "attempts": 1, "paymentId": "PAY-3F9A1C2B7D4E"}
```

Initialisation: `python scripts/seed_data.py` loads [seed/customers.json](seed/customers.json) and
[seed/products.json](seed/products.json). Table definitions are in [infra/storage.tf](../infra/storage.tf).
