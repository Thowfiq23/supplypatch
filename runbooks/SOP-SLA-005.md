# SOP-SLA-005 — Primary Warehouse Stockout and SLA Breach Risk (`STOCKOUT_ALLOCATION_FAILED`)

| Field | Value |
|---|---|
| Runbook code | `SOP-SLA-005` |
| Severity | P2 |
| Response SLA | 2 hours (act immediately when < 45 minutes remain) |
| Primary service | `wms-allocator` / `oms-api` |
| Error codes | `STOCKOUT_ALLOCATION_FAILED`, `SLA_BREACH_RISK` |
| Remediation action | `REROUTE_ORDER_WAREHOUSE` |

## 1. Symptoms

- `wms-allocator` emits `allocation.stockout` with `warehouse_code`, `sku_code`,
  requested quantity, and available-to-promise.
- An `EXPEDITED` order transitions to `BACKORDERED` even though another active
  warehouse has sufficient ATP.
- `oms-api` emits `sla.breach_risk` when less than 45 minutes remain before
  `orders.sla_due_at`.
- Primary warehouse on-hand stock is below `safety_stock` or below the requested
  quantity; the Control Tower highlights an SLA countdown.
- No inventory corruption is present; this is a sourcing/allocation decision.

## 2. Immediate Triage (first 5 minutes)

1. Confirm the order is still unshipped and its status is `BACKORDERED` or
   `ALLOCATING`. Do not reroute a shipped or cancelled order.
2. Calculate remaining SLA minutes from `orders.sla_due_at` using UTC.
3. Find the highest-ATP alternative warehouse that can service the destination
   city and is active. Exclude the primary warehouse from the ranking.
4. Check whether the alternative warehouse has a pick wave or carrier cut-off
   that can still meet the promise. A reroute that cannot ship is worse than an
   honest escalation.
5. Do not decrement stock manually. The reroute action must allocate and write
   the ledger entry atomically.

## 3. Diagnostic SQL (read-only role, `LIMIT <= 100`)

```sql
-- Order, SLA exposure, and current allocation state.
SELECT o.order_number,
       o.status,
       o.priority,
       o.ship_to_city,
       o.sla_due_at,
       EXTRACT(EPOCH FROM (o.sla_due_at - NOW()))::INT / 60 AS sla_minutes_remaining,
       w.code AS assigned_warehouse
FROM orders o
LEFT JOIN warehouses w ON w.id = o.assigned_warehouse_id
WHERE o.order_number = :order_number
LIMIT 10;
```

```sql
-- Multi-echelon ATP across active warehouses for the requested SKU.
SELECT w.id::TEXT AS warehouse_id,
       w.code AS warehouse_code,
       w.city,
       s.sku_code,
       i.on_hand_qty,
       i.allocated_qty,
       (i.on_hand_qty - i.allocated_qty) AS available_to_promise,
       i.safety_stock
FROM inventory i
JOIN warehouses w ON w.id = i.warehouse_id
JOIN skus s ON s.id = i.sku_id
WHERE s.sku_code = :sku_code
  AND w.is_active = TRUE
ORDER BY (i.on_hand_qty - i.allocated_qty) DESC
LIMIT 10;
```

```sql
-- Requested lines and quantities for the affected order.
SELECT o.order_number,
       s.sku_code,
       oi.ordered_qty,
       oi.allocated_qty
FROM orders o
JOIN order_items oi ON oi.order_id = o.id
JOIN skus s ON s.id = oi.sku_id
WHERE o.order_number = :order_number
ORDER BY s.sku_code
LIMIT 50;
```

```sql
-- Confirm the primary position is genuinely below safety stock.
SELECT w.code AS warehouse_code,
       s.sku_code,
       i.on_hand_qty,
       i.allocated_qty,
       i.safety_stock,
       i.reorder_point,
       (i.on_hand_qty - i.allocated_qty) AS available_to_promise
FROM inventory i
JOIN warehouses w ON w.id = i.warehouse_id
JOIN skus s ON s.id = i.sku_id
WHERE w.code = :warehouse_code
  AND s.sku_code = :sku_code
LIMIT 10;
```

## 4. Remediation

Use `REROUTE_ORDER_WAREHOUSE`; it is the only supported way to change the
assigned warehouse for an unshipped order.

1. Run dry-run. The action recomputes ATP across active warehouses, checks
   destination serviceability, and proposes the highest-ATP warehouse with
   enough stock to cover every line item.
2. Review the before/after preview: original warehouse, target warehouse,
   affected line items, and remaining SLA minutes.
3. Apply with a fresh approval token. The handler:
   - locks the target inventory rows in deterministic `(warehouse_id, sku_id)`
     order,
   - releases the original allocation if one exists,
   - updates `orders.assigned_warehouse_id`,
   - allocates the full order and appends `ORDER_ALLOC` ledger rows for the new
     warehouse plus any compensating release entry for the old one.
4. If no active warehouse can cover the full order, do not partially reroute.
   Escalate with `MANUAL_ESCALATION_ONLY` and propose a split shipment or
   customer-contact decision.
5. Notify customer success when the reroute changes the promised delivery date.

## 5. Verification

- The order has exactly one assigned warehouse and its items are allocated in
  that warehouse.
- Target ATP is non-negative and remains at or above safety stock after the
  allocation.
- Ledger rows net to zero for the old warehouse and to the ordered quantity for
  the new warehouse.
- The SLA countdown is still achievable for the target warehouse's carrier
  cut-off.
- The ATP audit returns zero drift rows.

## 6. Rollback

1. If dry-run shows no serviceable target or insufficient ATP, no state changes;
   escalate instead of forcing a reroute.
2. If apply fails mid-transaction, the whole allocation rolls back and the order
   remains with its original assignment.
3. If a committed reroute must be reversed before shipment, run a new reroute
   action back to the original warehouse (or the next-best option) so the
   release and allocation are both audited. Never edit `assigned_warehouse_id`
   or `allocated_qty` directly.
4. If the order already shipped from the new warehouse, do not reverse the
   inventory movement; open a fulfillment exception and preserve the audit log.

## 7. Escalation

| Trigger | Owner | Required evidence |
|---|---|---|
| < 45 minutes remaining and no target warehouse | Incident commander | Order number, SLA due time, ATP ranking |
| No warehouse can cover the full order | Fulfillment operations | Line items, per-warehouse ATP, split options |
| Reroute would miss carrier cut-off | Transportation lead | Target warehouse, cut-off time, ETA |
| Customer promise must change | Customer success | Order number, original ETA, revised ETA |

Escalate with the order number, SKU codes, ATP ranking, remaining SLA minutes,
and the proposed target warehouse. Do not include customer PII in shared
channels.
