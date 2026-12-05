# SOP-LOCK-001 — Inventory Allocation Lock Contention (`DB_LOCK_TIMEOUT`)

| Field | Value |
|---|---|
| Runbook code | `SOP-LOCK-001` |
| Severity | P1 |
| Response SLA | 30 minutes |
| Primary service | `wms-allocator` |
| Error codes | `DB_LOCK_TIMEOUT`, `LOCK_CONTENTION` |
| Remediation action | `RELEASE_STALE_LOCK_AND_REQUEUE` |

## 1. Symptoms

- Structured logs emit `lock_timeout.detected` with `warehouse_code`, `sku_code`,
  `order_number`, and `lock_timeout_ms`.
- Orders remain in `ALLOCATING` longer than the 5-second allocation lock timeout.
- The Control Tower shows an ATP freeze for one warehouse/SKU pair while other
  SKUs continue to allocate normally.
- `pg_stat_activity` shows sessions with `wait_event_type = 'Lock'`; one session
  holds `SELECT ... FOR UPDATE` on the affected `inventory` row.
- Pick waves that depend on the blocked allocation do not start.

Do **not** run `UPDATE inventory` or terminate sessions manually. The allocator
owns the lock lifecycle and the Chaos Lab lock holder has a 120-second TTL.

## 2. Immediate Triage (first 5 minutes)

1. Confirm the incident is scoped to one warehouse/SKU pair. If multiple pairs
   are blocked, escalate immediately as a database-wide contention event.
2. Capture the blocking and blocked PIDs, the blocked query text, and the
   correlation ID from the incident.
3. Check whether the blocking session belongs to the managed Chaos Lab registry.
   If it does, the supported fix is the approved lock-release action below, not
   `pg_terminate_backend`.
4. Verify that no pick wave or shipment confirmation has already consumed the
   blocked allocation before releasing anything.

## 3. Diagnostic SQL (read-only role, `LIMIT <= 100`)

```sql
-- Blocked versus blocking sessions for the affected warehouse/SKU.
SELECT blocked.pid           AS blocked_pid,
       blocked.usename       AS blocked_user,
       blocked.state         AS blocked_state,
       blocking.pid          AS blocking_pid,
       blocking.usename      AS blocking_user,
       blocking.state        AS blocking_state,
       COALESCE(EXTRACT(EPOCH FROM (NOW() - blocked.query_start))::INT, 0)
                             AS wait_seconds,
       LEFT(blocked.query, 200)  AS blocked_query,
       LEFT(blocking.query, 200) AS blocking_query
FROM pg_stat_activity blocked
JOIN pg_locks bl ON bl.pid = blocked.pid AND NOT bl.granted
JOIN pg_locks kl ON kl.locktype = bl.locktype
     AND kl.relation IS NOT DISTINCT FROM bl.relation
     AND kl.page IS NOT DISTINCT FROM bl.page
     AND kl.tuple IS NOT DISTINCT FROM bl.tuple
     AND kl.pid <> bl.pid AND kl.granted
JOIN pg_stat_activity blocking ON blocking.pid = kl.pid
LIMIT 20;
```

```sql
-- Orders stuck in ALLOCATING for the affected warehouse.
SELECT o.order_number,
       o.status,
       o.priority,
       o.sla_due_at,
       w.code AS warehouse_code,
       s.sku_code,
       oi.ordered_qty,
       oi.allocated_qty
FROM orders o
JOIN warehouses w ON w.id = o.assigned_warehouse_id
JOIN order_items oi ON oi.order_id = o.id
JOIN skus s ON s.id = oi.sku_id
WHERE o.status = 'ALLOCATING'
  AND w.code = :warehouse_code
ORDER BY o.sla_due_at ASC
LIMIT 50;
```

```sql
-- Confirm recorded allocation still matches open order items.
SELECT i.allocated_qty AS recorded_allocated,
       COALESCE(SUM(oi.allocated_qty)
                FILTER (WHERE o.status IN ('ALLOCATING', 'ALLOCATED')), 0)::INT
                AS true_open_allocated,
       (i.on_hand_qty - i.allocated_qty) AS available_to_promise
FROM inventory i
JOIN warehouses w ON w.id = i.warehouse_id
JOIN skus s ON s.id = i.sku_id
LEFT JOIN orders o ON o.assigned_warehouse_id = i.warehouse_id
LEFT JOIN order_items oi ON oi.order_id = o.id AND oi.sku_id = i.sku_id
WHERE w.code = :warehouse_code
  AND s.sku_code = :sku_code
GROUP BY i.id, i.on_hand_qty, i.allocated_qty
LIMIT 10;
```

## 4. Remediation

Use `RELEASE_STALE_LOCK_AND_REQUEUE`; never issue ad-hoc SQL against production.

1. Run the action in **dry-run** mode. The dry-run inspects the managed lock
   registry, reports the blocking PID and affected orders, and confirms that no
   committed shipment exists.
2. Review the before/after preview and blast radius. The action must only touch
   the reported warehouse/SKU pair and orders stuck in `ALLOCATING`.
3. Request a fresh HMAC approval token (10-minute TTL) and apply the action.
4. The handler rolls back the registered lock holder, then re-allocates stuck
   orders idempotently in deterministic `(warehouse_id, sku_id)` order. Each
   successful allocation appends one `ORDER_ALLOC` ledger row keyed by the order
   number, so a retry cannot double-allocate.
5. If the lock holder is not managed by SupplyPatch, stop and escalate to the
   database on-call. Do not kill an unknown session.

## 5. Verification

- `pg_stat_activity` has no ungranted locks for the affected relation.
- No baseline order remains in `ALLOCATING` beyond the next scheduler cycle.
- The ATP audit returns zero rows and available-to-promise is non-negative.
- `inventory_ledger` contains exactly one `ORDER_ALLOC` row per reallocated
  order/SKU and no duplicate `reference_id` pairs.

## 6. Rollback

1. If dry-run validation fails, no state has changed; close the action and
   continue triage.
2. If apply fails mid-transaction, the executor rolls back the whole
   transaction. The lock holder's TTL releases the lock within 120 seconds.
3. If a reallocation was committed against the wrong order, do not edit
   `inventory.allocated_qty` directly. Cancel the allocation through the OMS
   service and append the compensating `ORDER_CANCEL` ledger entry.
4. Preserve the `patch_audit_log` row and the before/after snapshots for RCA.

## 7. Escalation

| Trigger | Owner | Required evidence |
|---|---|---|
| No progress after 15 minutes | Database on-call | Blocking/blocked PIDs, query text, lock wait duration |
| SLA breach imminent (< 10 minutes) | Incident commander | Affected orders, SLA due times, correlation ID |
| Unknown lock holder or multiple warehouses blocked | Platform lead + DBA | `pg_locks` snapshot, session ownership, blast radius |
| Data corruption suspected | Inventory control owner | ATP audit output, ledger references, audit log ID |

Escalate with the incident key, correlation ID, exact SQL output, and the
approval token status. Never include credentials or raw customer PII.
