# SOP-INV-002 — ATP Invariant Breach and Orphaned Allocations (`ATP_INVARIANT_BREACH`)

| Field | Value |
|---|---|
| Runbook code | `SOP-INV-002` |
| Severity | P1 |
| Response SLA | 30 minutes |
| Primary service | `inventory-auditor` |
| Error codes | `ATP_INVARIANT_BREACH`, `NEGATIVE_ATP` |
| Remediation action | `RECONCILE_ALLOCATED_INVENTORY` |

## 1. Symptoms

- `inventory-auditor` emits `atp.invariant.breach` with the warehouse, SKU,
  recorded allocation, and true open allocation.
- `inventory.allocated_qty` differs from the sum of `order_items.allocated_qty`
  for orders in `ALLOCATING` or `ALLOCATED`.
- `available_to_promise = on_hand_qty - allocated_qty` is negative for one or
  more positions, and pick waves are blocked.
- A cancelled or failed order may still have its allocation reflected in
  inventory, usually after a mid-transaction crash during cancellation.
- Customer-facing ATP may understate or overstate available stock.

## 2. Immediate Triage (first 5 minutes)

1. Identify every drifted position and whether any order has already shipped
   against it. Shipped orders must not be re-allocated.
2. Determine the last known good ledger entry for each position and the
   correlation ID of the failing cancellation.
3. Freeze new allocation for the affected warehouse/SKU pairs if negative ATP
   could cause overselling.
4. Do not run manual `UPDATE inventory` statements. Reconciliation must go
   through the audited action so before/after snapshots and ledger entries exist.

## 3. Diagnostic SQL (read-only role, `LIMIT <= 100`)

```sql
-- Canonical ATP drift audit.
SELECT i.id::TEXT AS inventory_id,
       w.code AS warehouse_code,
       s.sku_code,
       i.on_hand_qty,
       i.allocated_qty AS recorded_allocated,
       COALESCE(SUM(oi.allocated_qty)
                FILTER (WHERE o.status IN ('ALLOCATING', 'ALLOCATED')), 0)::INT
                AS true_open_allocated,
       (i.on_hand_qty - i.allocated_qty) AS current_atp
FROM inventory i
JOIN warehouses w ON w.id = i.warehouse_id
JOIN skus s ON s.id = i.sku_id
LEFT JOIN orders o ON o.assigned_warehouse_id = i.warehouse_id
LEFT JOIN order_items oi ON oi.order_id = o.id AND oi.sku_id = i.sku_id
GROUP BY i.id, w.code, s.sku_code, i.on_hand_qty, i.allocated_qty
HAVING i.allocated_qty <> COALESCE(
           SUM(oi.allocated_qty)
           FILTER (WHERE o.status IN ('ALLOCATING', 'ALLOCATED')), 0)
    OR (i.on_hand_qty - i.allocated_qty) < 0
LIMIT 50;
```

```sql
-- Recent ledger movements for the affected position.
SELECT l.id,
       l.reason_code,
       l.reference_id,
       l.delta_on_hand,
       l.delta_allocated,
       l.created_at
FROM inventory_ledger l
JOIN warehouses w ON w.id = l.warehouse_id
JOIN skus s ON s.id = l.sku_id
WHERE w.code = :warehouse_code
  AND s.sku_code = :sku_code
ORDER BY l.created_at DESC, l.id DESC
LIMIT 100;
```

```sql
-- Open order items that should drive recorded allocation.
SELECT o.order_number,
       o.status,
       oi.ordered_qty,
       oi.allocated_qty,
       o.updated_at
FROM orders o
JOIN order_items oi ON oi.order_id = o.id
JOIN skus s ON s.id = oi.sku_id
WHERE s.sku_code = :sku_code
  AND o.status IN ('ALLOCATING', 'ALLOCATED')
ORDER BY o.updated_at ASC
LIMIT 100;
```

## 4. Remediation

Use `RECONCILE_ALLOCATED_INVENTORY`. The action recomputes allocation from
authoritative open order items; it does not accept a hand-entered quantity.

1. Run dry-run and compare the proposed `allocated_qty` with the recorded value
   for every affected position. Confirm the proposed ATP is non-negative.
2. Verify the blast radius includes only the drifted inventory rows and open
   orders. Any `SHIPPED` or `CANCELLED` order is excluded by definition.
3. Apply with a fresh approval token. The executor:
   - locks affected inventory rows in deterministic `(warehouse_id, sku_id)`
     order,
   - sets `allocated_qty` to the recomputed open allocation,
   - increments `inventory.version`,
   - appends one `PATCH_RECONCILE` ledger row with the exact delta and a
     deterministic reference such as `RECONCILE-<inventory_id>`.
4. If multiple positions drift, reconcile them in one action only when they
   share the same root cause; otherwise split into separate approvals.

## 5. Verification

- The canonical ATP drift query returns zero rows.
- `inventory.allocated_qty` equals the sum of open `ALLOCATING`/`ALLOCATED`
  order-item allocations for every position.
- No ATP is negative and no position is below zero on hand.
- Exactly one `PATCH_RECONCILE` ledger row exists per reconciled position, with
  `delta_allocated` equal to the before/after difference.
- Blocked pick waves resume and no duplicate shipments appear.

## 6. Rollback

1. If dry-run output is wrong, change nothing and re-run diagnostics.
2. If apply fails before commit, the transaction rolls back and the audit row is
   marked failed; inventory is unchanged.
3. If a committed reconciliation is later proven wrong, create a new
   reconciliation action from the corrected open-order state. Never delete the
   original `PATCH_RECONCILE` row.
4. If customer commitments were already made against the wrong ATP, notify
   fulfillment operations and inventory control before reversing anything.

## 7. Escalation

| Trigger | Owner | Required evidence |
|---|---|---|
| Negative ATP affects an expedited order | Incident commander | Drift query output, affected orders, SLA due times |
| Drift spans more than one warehouse | Inventory control lead | Per-warehouse drift summary and ledger history |
| Suspected double shipment | Fulfillment operations | Shipment IDs, order numbers, ledger entries |
| Recurring drift after two reconciliations | Platform engineering | Audit log IDs, correlation IDs, cancellation traces |

Escalate with the inventory IDs, warehouse/SKU pairs, recorded versus true
allocation, and the audit log ID. Do not include customer PII in tickets.
