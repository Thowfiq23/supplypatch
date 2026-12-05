# SOP-EDI-003 — Malformed Partner EDI Payload and DLQ Replay (`EDI_SCHEMA_VALIDATION_FAILED`)

| Field | Value |
|---|---|
| Runbook code | `SOP-EDI-003` |
| Severity | P2 |
| Response SLA | 2 hours |
| Primary service | `edi-gateway` |
| Error codes | `EDI_SCHEMA_VALIDATION_FAILED`, `DUPLICATE_EXTERNAL_ORDER_REF` |
| Remediation action | `PATCH_AND_REPLAY_DLQ` |

## 1. Symptoms

- The EDI gateway emits `edi.schema.validation_failed` with the partner,
  external order reference, and validation-error count.
- `integration_dlq` contains one or more rows with `status = 'FAILED'` and a
  non-empty `validation_errors` JSON array.
- Common causes: `quantity` is a string such as `"five"`, `sku_code` does not
  exist (`SKU-9999`), `ship_to_city` is missing, or `external_order_ref`
  duplicates an order that already exists.
- The partner reports an order that never appeared in the OMS.
- No partial order is created; the gateway rejects the whole payload atomically.

## 2. Immediate Triage (first 5 minutes)

1. Count failed DLQ rows by partner and error code. Confirm the failure is
   payload-specific rather than a partner-wide outage.
2. Open the DLQ Inspector and compare `raw_payload` with the Pydantic error
   paths. Do not edit the raw payload in the database.
3. For duplicate-reference errors, find the existing order before replaying.
   Replay must never create a second order for the same external reference.
4. Confirm the partner is authorized to resend and that no newer corrected
   payload is already queued.

## 3. Diagnostic SQL (read-only role, `LIMIT <= 100`)

```sql
-- Failed payloads awaiting triage.
SELECT d.id::TEXT AS dlq_id,
       d.source_system,
       d.idempotency_key,
       d.error_code,
       d.status,
       d.created_at,
       d.validation_errors,
       LEFT(d.raw_payload::TEXT, 500) AS raw_payload_preview
FROM integration_dlq d
WHERE d.status = 'FAILED'
ORDER BY d.created_at ASC
LIMIT 50;
```

```sql
-- Check for an order that already owns the external reference.
SELECT o.order_number,
       o.external_order_ref,
       o.status,
       o.assigned_warehouse_id,
       o.created_at
FROM orders o
WHERE o.external_order_ref = :external_order_ref
LIMIT 10;
```

```sql
-- Inspect one payload's validation errors without mutating it.
SELECT d.id::TEXT AS dlq_id,
       jsonb_array_elements(d.validation_errors) AS validation_error
FROM integration_dlq d
WHERE d.id = :dlq_id
LIMIT 100;
```

```sql
-- Confirm replay outcome and idempotency history.
SELECT d.id::TEXT AS dlq_id,
       d.status,
       d.replayed_order_id,
       d.replayed_at,
       o.order_number
FROM integration_dlq d
LEFT JOIN orders o ON o.id = d.replayed_order_id
WHERE d.idempotency_key = :idempotency_key
LIMIT 10;
```

## 4. Remediation

Use `PATCH_AND_REPLAY_DLQ`; never insert into `orders` manually.

1. Validate the partner's corrected values against the order-ingest schema
   before creating a patch. Keep the original `raw_payload` unchanged.
2. Create a `patched_payload` containing only the corrected fields. Unknown
   fields are rejected by `extra="forbid"`.
3. Run dry-run. The handler validates the patched payload, resolves SKU codes
   against `skus`, checks `external_order_ref` uniqueness, and shows the order
   and line items that would be created.
4. Apply with a fresh approval token. The replay runs in one transaction:
   inserts the order and items, sets `integration_dlq.status = 'REPLAYED'`,
   stores `replayed_order_id` and `replayed_at`.
5. Replaying the same DLQ row again must return the existing order (idempotent)
   rather than creating a duplicate. If the external reference already belongs
   to a different order, stop and escalate; do not overwrite it.
6. If the partner confirms the payload should be abandoned, mark the row
   `DISCARDED` with an operator note. Do not delete audit rows.

## 5. Verification

- The DLQ row is `REPLAYED` and has a non-null `replayed_order_id`.
- Exactly one order exists for the external reference.
- Order items match the patched quantities and valid SKU codes.
- Inventory allocation remains consistent; no negative ATP or duplicate ledger
  entry appears.
- The partner receives the order acknowledgement with the OMS order number.

## 6. Rollback

1. If validation fails during dry-run, no order exists; fix the patch and retry.
2. If apply fails, the transaction rolls back and the DLQ row stays `FAILED`.
3. If a replayed order is wrong, cancel it through the OMS cancellation path so
   the allocation is released and a compensating ledger entry is written. Then
   mark the DLQ row `DISCARDED` and ask the partner for a corrected payload.
4. Never delete the order, DLQ row, or audit log to hide a bad replay.

## 7. Escalation

| Trigger | Owner | Required evidence |
|---|---|---|
| Duplicate external reference across two orders | Integration lead | Both order numbers, DLQ ID, partner reference |
| Partner schema changed without notice | Partner engineering | Raw payload, validation errors, partner contact |
| Replay repeatedly fails validation | EDI mapping owner | Patched payload diff, error paths, timestamps |
| Customer-impacting delay beyond 2 hours | Incident commander | Affected order count, SLA exposure, partner status |

Escalate with the DLQ ID, idempotency key, external order reference, and the
exact validation-error paths. Redact customer names and addresses in tickets.
