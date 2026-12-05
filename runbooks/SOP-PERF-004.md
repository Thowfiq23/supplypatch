# SOP-PERF-004 — Query Timeout and Batch Dispatch Stall (`QUERY_TIMEOUT_EXCEEDED`)

| Field | Value |
|---|---|
| Runbook code | `SOP-PERF-004` |
| Severity | P2 |
| Response SLA | 2 hours |
| Primary service | `db-monitor` / `batch-dispatcher` |
| Error codes | `QUERY_TIMEOUT_EXCEEDED`, `STATEMENT_TIMEOUT` |
| Remediation action | `CLEAR_STALLED_BATCH_AND_INDEX_ADVICE` |

## 1. Symptoms

- `db-monitor` emits `query.statement_timeout` after the read-only role exceeds
  its 3000 ms `statement_timeout`.
- The dispatch monitor logs `batch.dispatch.stalled`; its checkpoint does not
  advance for two or more cycles.
- p95 latency rises on diagnostic queries, while simple primary-key lookups
  remain fast.
- `EXPLAIN` shows a sequential scan over `inventory_ledger` or `incident_logs`,
  often caused by a leading-wildcard `LIKE '%...%'` predicate.
- No data corruption is implied; the failure is latency and job progress.

## 2. Immediate Triage (first 5 minutes)

1. Confirm the timeout is isolated to the batch monitor and not a database-wide
   saturation event. Check active sessions and wait events.
2. Identify the exact query fingerprint and whether it runs on the read-only
   role. Application writes must never be routed through the diagnostic engine.
3. Check whether the batch can safely restart from its last committed
   checkpoint. Do not advance a checkpoint past unprocessed work.
4. Capture `EXPLAIN` output before changing indexes or query shape.

## 3. Diagnostic SQL (read-only role, `LIMIT <= 100`)

```sql
-- Active sessions and waits on the read-only role.
SELECT pid,
       usename,
       state,
       wait_event_type,
       wait_event,
       COALESCE(EXTRACT(EPOCH FROM (NOW() - query_start))::INT, 0) AS runtime_seconds,
       LEFT(query, 300) AS query_preview
FROM pg_stat_activity
WHERE usename = 'supplypatch_readonly'
ORDER BY runtime_seconds DESC
LIMIT 20;
```

```sql
-- Table and index sizes for the suspected hot tables.
SELECT relname AS table_name,
       pg_size_pretty(pg_total_relation_size(relid)) AS total_size,
       pg_size_pretty(pg_relation_size(relid)) AS heap_size
FROM pg_catalog.pg_statio_user_tables
WHERE relname IN ('inventory_ledger', 'incident_logs', 'orders', 'order_items')
ORDER BY pg_total_relation_size(relid) DESC
LIMIT 20;
```

```sql
-- Existing indexes that could serve warehouse/SKU/created_at access.
SELECT indexname,
       indexdef
FROM pg_indexes
WHERE schemaname = 'public'
  AND tablename IN ('inventory_ledger', 'incident_logs')
ORDER BY tablename, indexname
LIMIT 50;
```

```sql
-- Plan only; do not use ANALYZE on a query that already times out.
EXPLAIN (COSTS, VERBOSE)
SELECT l.id, l.reason_code, l.reference_id, l.created_at
FROM inventory_ledger l
JOIN warehouses w ON w.id = l.warehouse_id
JOIN skus s ON s.id = l.sku_id
WHERE w.code = :warehouse_code
  AND s.sku_code = :sku_code
ORDER BY l.created_at DESC
LIMIT 100;
```

```sql
-- Batch checkpoint state, if the monitor persists progress.
SELECT job_name,
       last_checkpoint_at,
       status,
       updated_at
FROM batch_job_checkpoints
WHERE job_name = :job_name
LIMIT 10;
```

If `batch_job_checkpoints` is not present in the current schema, use the
application job-status endpoint instead; do not create tables during an incident.

## 4. Remediation

Use `CLEAR_STALLED_BATCH_AND_INDEX_ADVICE` for the application-side recovery.

1. Run dry-run. Confirm the stalled job, last committed checkpoint, and the
   exact query plan that exceeded the timeout.
2. Apply the action with a fresh approval token. It marks the stalled run
   `FAILED`/requeued, resets the in-memory progress marker, and returns a
   concrete index and keyset-pagination recommendation.
3. Re-run the batch from the last committed checkpoint. The job must be
   idempotent per order/ledger reference; a retry must not duplicate ledger rows.
4. For the long-term fix, add the recommended composite index through a reviewed
   Alembic migration (for example `(warehouse_id, sku_id, created_at DESC)` on
   `inventory_ledger`). Use `CREATE INDEX CONCURRENTLY` in production change
   windows; the patch executor does not run DDL.
5. Replace leading-wildcard scans with prefix search, trigram/FTS indexes, or
   keyset pagination on `(created_at, id)`. Keep every diagnostic query under the
   100-row `LIMIT` and the 3000 ms statement timeout.

## 5. Verification

- The batch monitor advances its checkpoint for two consecutive cycles.
- The diagnostic query completes well under 3000 ms with an index scan.
- No duplicate ledger or order rows were created by the retry.
- p95 latency for the affected query returns to baseline.
- The index is present, valid, and does not degrade write latency beyond the
  agreed threshold.

## 6. Rollback

1. If dry-run shows unprocessed work after the checkpoint, do not apply; fix the
   checkpoint selection first.
2. If the requeue action fails, leave the job stopped and escalate; do not force
   a checkpoint forward.
3. If a new index causes write regression, drop it concurrently during a change
   window and restore the previous query plan.
4. If a retry created duplicate work, stop the job, identify duplicates by
   natural reference, and reconcile through the audited service path.

## 7. Escalation

| Trigger | Owner | Required evidence |
|---|---|---|
| Timeout affects writes or the app engine | Database on-call | `pg_stat_activity`, wait events, engine role |
| Batch stalled more than 2 cycles | Batch platform owner | Job name, checkpoint, missed cycles |
| Plan still sequential after index | Query performance lead | `EXPLAIN` before/after, table statistics |
| SLA-impacting dispatch delay | Incident commander | Affected orders, dispatch backlog, ETA |

Escalate with the query fingerprint, `EXPLAIN` output, job name, checkpoint, and
the last successful run timestamp. Do not paste connection strings or secrets.
