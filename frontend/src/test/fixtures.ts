import type {
  BlastRadius,
  ChaosResetResponse,
  ChaosTriggerResponse,
  DashboardSummary,
  DlqEntry,
  DryRunResponse,
  Incident,
  IncidentDetail,
  IncidentLog,
  Inventory,
  JsonObject,
  PatchApplyResponse,
  PatchAuditLog,
  Runbook,
  RunbookSearchResult,
  TriageRun,
} from "@/types/api";

export const TEST_NOW = new Date("2026-12-06T12:00:00.000Z");

export const DASHBOARD_SUMMARY: DashboardSummary = {
  generated_at: "2026-12-06T12:00:00.000Z",
  open_p1: 2,
  open_p2: 3,
  open_p3: 0,
  total_open: 5,
  sla_breaching_soon: 2,
  low_atp_skus: 4,
  dlq_failed: 3,
};

export const INCIDENTS: readonly Incident[] = [
  {
    id: "incident-p1-lock",
    incident_key: "SP-1001",
    scenario_code: "INC-01",
    title: "Inventory allocation lock contention",
    description: "Orders are stuck in ALLOCATING behind a stale row lock.",
    severity: "P1",
    status: "OPEN",
    correlation_id: "corr-sp-1001",
    error_code: "DB_LOCK_TIMEOUT",
    sla_due_at: "2026-12-06T12:30:00.000Z",
    created_at: "2026-12-06T11:48:00.000Z",
    resolved_at: null,
    sla_remaining_seconds: 1_800,
  },
  {
    id: "incident-p2-edi",
    incident_key: "SP-1003",
    scenario_code: "INC-03",
    title: "Malformed partner EDI payloads",
    description: "Three payloads are parked in the dead-letter queue.",
    severity: "P2",
    status: "TRIAGING",
    correlation_id: "corr-sp-1003",
    error_code: "EDI_SCHEMA_VALIDATION_FAILED",
    sla_due_at: "2026-12-06T13:05:00.000Z",
    created_at: "2026-12-06T11:40:00.000Z",
    resolved_at: null,
    sla_remaining_seconds: 3_900,
  },
  {
    id: "incident-p2-breach",
    incident_key: "SP-1005",
    scenario_code: "INC-05",
    title: "Primary warehouse stockout risk",
    description: "An expedited Chennai order is backordered.",
    severity: "P2",
    status: "PATCH_READY",
    correlation_id: "corr-sp-1005",
    error_code: "STOCKOUT_ALLOCATION_FAILED",
    sla_due_at: "2026-12-06T11:55:00.000Z",
    created_at: "2026-12-06T11:53:00.000Z",
    resolved_at: null,
    sla_remaining_seconds: -300,
  },
  {
    id: "incident-resolved",
    incident_key: "SP-1002",
    scenario_code: "INC-02",
    title: "Resolved allocation drift",
    description: "Inventory was reconciled after approval.",
    severity: "P1",
    status: "RESOLVED",
    correlation_id: "corr-sp-1002",
    error_code: "ATP_INVARIANT_BREACH",
    sla_due_at: "2026-12-06T11:30:00.000Z",
    created_at: "2026-12-06T11:00:00.000Z",
    resolved_at: "2026-12-06T11:40:00.000Z",
    sla_remaining_seconds: -1_800,
  },
];

function inventoryRow(
  overrides: Partial<Inventory> &
    Pick<
      Inventory,
      | "id"
      | "warehouse_code"
      | "warehouse_name"
      | "warehouse_city"
      | "sku_code"
      | "sku_name"
      | "on_hand_qty"
      | "allocated_qty"
      | "available_to_promise"
      | "is_low_stock"
    >,
): Inventory {
  return {
    warehouse_id: "warehouse-chn",
    sku_id: "sku-default",
    sku_category: "Hardware",
    safety_stock: 15,
    reorder_point: 30,
    version: 2,
    updated_at: "2026-12-06T11:59:00.000Z",
    ...overrides,
  };
}

export const INVENTORY: readonly Inventory[] = [
  inventoryRow({
    id: "inventory-negative",
    warehouse_code: "WH-CHN-01",
    warehouse_name: "Chennai Hub",
    warehouse_city: "Chennai",
    sku_code: "SKU-1001",
    sku_name: "Steel Bracket",
    on_hand_qty: 10,
    allocated_qty: 14,
    available_to_promise: -4,
    is_low_stock: true,
  }),
  inventoryRow({
    id: "inventory-low",
    warehouse_id: "warehouse-blr",
    warehouse_code: "WH-BLR-01",
    warehouse_name: "Bengaluru Hub",
    warehouse_city: "Bengaluru",
    sku_code: "SKU-1002",
    sku_name: "Hydraulic Seal",
    on_hand_qty: 40,
    allocated_qty: 38,
    available_to_promise: 2,
    is_low_stock: true,
  }),
  inventoryRow({
    id: "inventory-healthy",
    warehouse_id: "warehouse-mum",
    warehouse_code: "WH-MUM-01",
    warehouse_name: "Mumbai Hub",
    warehouse_city: "Mumbai",
    sku_code: "SKU-1003",
    sku_name: "Servo Motor",
    on_hand_qty: 100,
    allocated_qty: 20,
    available_to_promise: 80,
    is_low_stock: false,
  }),
];

export const CHAOS_TRIGGER_RESPONSE: ChaosTriggerResponse = {
  scenario_id: "INC-01",
  incident_id: "incident-p1-lock",
  incident_key: "SP-1001",
  status: "INJECTED",
  summary: "Managed row lock is blocking allocation on WH-CHN-01 / SKU-1001.",
  details: {
    warehouse_code: "WH-CHN-01",
    sku_code: "SKU-1001",
  },
};

export const CHAOS_RESET_RESPONSE: ChaosResetResponse = {
  status: "RESET",
  restored_inventory_rows: 2,
  removed_orders: 4,
  cleared_dlq_rows: 3,
  cleared_incident_logs: 12,
  cleared_triage_runs: 1,
};

export const INCIDENT_LOGS: readonly IncidentLog[] = [
  {
    id: 1042,
    incident_id: "incident-p1-lock",
    correlation_id: "corr-sp-1001",
    service: "order-service",
    level: "ERROR",
    event: "allocation.lock_wait",
    message:
      "Order ORD-2026-1001 has waited 92s for the inventory row lock on WH-CHN-01 / SKU-1001.",
    context_json: {
      order_number: "ORD-2026-1001",
      warehouse_code: "WH-CHN-01",
      sku_code: "SKU-1001",
      wait_ms: 92_140,
      lock_pid: 4_812,
    },
    created_at: "2026-12-06T11:57:40.000Z",
  },
  {
    id: 1041,
    incident_id: "incident-p1-lock",
    correlation_id: "corr-sp-1001",
    service: "inventory-service",
    level: "WARNING",
    event: "inventory.atp_drift",
    message:
      "Allocated quantity exceeds on-hand stock for SKU-1001; available-to-promise is -4.",
    context_json: {
      sku_code: "SKU-1001",
      warehouse_code: "WH-CHN-01",
      available_to_promise: -4,
    },
    created_at: "2026-12-06T11:56:10.000Z",
  },
  {
    id: 1040,
    incident_id: "incident-p1-lock",
    correlation_id: "corr-sp-1001",
    service: "allocation-worker",
    level: "INFO",
    event: "allocation.requeue_scheduled",
    message:
      "Allocation retry scheduled for ORD-2026-1001 after the lock wait threshold was crossed.",
    context_json: {
      order_number: "ORD-2026-1001",
      retry_after_ms: 5_000,
      attempt: 2,
    },
    created_at: "2026-12-06T11:55:32.000Z",
  },
  {
    id: 1039,
    incident_id: "incident-p1-lock",
    correlation_id: "corr-sp-1001",
    service: "chaos-runner",
    level: "DEBUG",
    event: "worker.lock_probe",
    message:
      "Seeded a managed row lock with a 120s TTL to reproduce allocation contention.",
    context_json: {
      scenario_code: "INC-01",
      lock_pid: 4_812,
      ttl_seconds: 120,
    },
    created_at: "2026-12-06T11:54:58.000Z",
  },
];

export const INCIDENT_DETAIL: IncidentDetail = {
  id: "incident-p1-lock",
  incident_key: "SP-1001",
  scenario_code: "INC-01",
  title: "Inventory allocation lock contention",
  description:
    "Orders are stuck in ALLOCATING behind a stale inventory row lock on WH-CHN-01 / SKU-1001.",
  severity: "P1",
  status: "OPEN",
  correlation_id: "corr-sp-1001",
  error_code: "DB_LOCK_TIMEOUT",
  sla_due_at: "2026-12-06T12:30:00.000Z",
  created_at: "2026-12-06T11:48:00.000Z",
  resolved_at: null,
  sla_remaining_seconds: 1_800,
  logs: INCIDENT_LOGS,
};

export const BLAST_RADIUS: BlastRadius = {
  affected_order_ids: ["ORD-2026-1001", "ORD-2026-1002"],
  affected_warehouses: ["WH-CHN-01"],
  affected_skus: ["SKU-1001"],
  impacted_units: 6,
  sla_breach_imminent: true,
};

export const TRIAGE_RUN: TriageRun = {
  id: "triage-run-1001",
  incident_id: "incident-p1-lock",
  llm_provider: "mock",
  llm_model: "openai/gpt-oss-120b",
  diagnostic_results: {
    scenario_code: "INC-01",
    error_code: "DB_LOCK_TIMEOUT",
    queries: [
      {
        template_code: "baseline_stuck_orders",
        title: "Stuck allocation orders",
        status: "ok",
        blast_radius_role: "impact",
        result: {
          columns: ["order_number", "status", "warehouse_code", "wait_ms"],
          rows: [
            {
              order_number: "ORD-2026-1001",
              status: "ALLOCATING",
              warehouse_code: "WH-CHN-01",
              wait_ms: 92_140,
            },
            {
              order_number: "ORD-2026-1002",
              status: "ALLOCATING",
              warehouse_code: "WH-CHN-01",
              wait_ms: 78_600,
            },
          ],
          row_count: 2,
          duration_ms: 12.4,
          truncated: false,
        },
        error: null,
      },
      {
        template_code: "baseline_atp_drift",
        title: "ATP drift scan",
        status: "ok",
        blast_radius_role: "context",
        result: {
          columns: [
            "warehouse_code",
            "sku_code",
            "on_hand_qty",
            "allocated_qty",
            "available_to_promise",
          ],
          rows: [
            {
              warehouse_code: "WH-CHN-01",
              sku_code: "SKU-1001",
              on_hand_qty: 10,
              allocated_qty: 14,
              available_to_promise: -4,
            },
          ],
          row_count: 1,
          duration_ms: 8.1,
          truncated: false,
        },
        error: null,
      },
      {
        template_code: "dispatch_batch_health",
        title: "Dispatch batch health",
        status: "skipped",
        blast_radius_role: "context",
        result: null,
        error: "Template requires an order_number parameter.",
      },
    ],
    blast_radius: BLAST_RADIUS,
  },
  blast_radius: BLAST_RADIUS,
  retrieved_runbooks: [
    {
      runbook_code: "SOP-DB-LOCK-001",
      title: "Release stale allocation locks",
      score: 0.94,
      content_markdown:
        "# Release stale allocation locks\n\n1. Confirm the lock holder PID is managed by the Chaos Lab.\n2. Verify no active pick wave is using the held SKU.\n3. Release the lock and requeue every ALLOCATING order in deterministic order.\n4. Re-check ATP after the requeue completes.",
    },
    {
      runbook_code: "SOP-INVENTORY-RECONCILE",
      title: "Reconcile allocated inventory drift",
      score: 0.81,
      content_markdown:
        "# Reconcile allocated inventory\n\nUse the inventory ledger as the source of truth. Recompute allocated quantities for the affected warehouse and SKU, then repair any negative available-to-promise positions.",
    },
  ],
  triage_plan: {
    root_cause:
      "A managed inventory row lock is blocking allocation workers, leaving two orders stuck in ALLOCATING and driving ATP for SKU-1001 below zero.",
    contributing_factors: [
      "A stale row lock has been held for more than 90 seconds.",
      "The allocation retry loop keeps contending on the same SKU.",
      "Recorded allocated quantity exceeds on-hand stock.",
    ],
    cited_runbook_codes: ["SOP-DB-LOCK-001", "SOP-INVENTORY-RECONCILE"],
    confidence_score: 0.86,
    remediation: {
      action_type: "RELEASE_STALE_LOCK_AND_REQUEUE",
      target_ids: ["WH-CHN-01:SKU-1001"],
      parameters: {
        warehouse_code: "WH-CHN-01",
        sku_code: "SKU-1001",
      },
      explanation:
        "Release the managed stale lock and requeue the two ALLOCATING orders so allocation can proceed serially.",
      rollback_strategy:
        "Re-acquire the lock boundary and restore the previous order statuses from the immutable audit snapshot.",
    },
    customer_rca_markdown:
      "# Customer RCA\n\nAllocation was delayed by a stale lock. The lock was released and affected orders were requeued.",
  },
  critic_status: "APPROVED_FOR_DRYRUN",
  critic_notes:
    "The remediation is a typed, bounded action with explicit target IDs. No SQL is model-generated, and the approval token remains mandatory.",
  duration_ms: 6_912,
  created_at: "2026-12-06T11:58:30.000Z",
  trace: [
    { node: "collect_context", status: "completed", duration_ms: 420 },
    {
      node: "run_readonly_diagnostics",
      status: "completed",
      duration_ms: 910,
    },
    { node: "retrieve_runbooks", status: "completed", duration_ms: 260 },
    {
      node: "synthesize_triage_plan",
      status: "completed",
      duration_ms: 5_310,
    },
    { node: "safety_critic_gate", status: "completed", duration_ms: 12 },
  ],
};

const DRY_RUN_BEFORE_SNAPSHOT: JsonObject = {
  action_type: "RELEASE_STALE_LOCK_AND_REQUEUE",
  incident_key: "SP-1001",
  active_locks: [
    {
      pid: 4_812,
      warehouse_code: "WH-CHN-01",
      sku_code: "SKU-1001",
      age_seconds: 95,
    },
  ],
  orders: [
    {
      order_number: "ORD-2026-1001",
      status: "ALLOCATING",
      assigned_warehouse_code: "WH-CHN-01",
    },
    {
      order_number: "ORD-2026-1002",
      status: "ALLOCATING",
      assigned_warehouse_code: "WH-CHN-01",
    },
  ],
};

const DRY_RUN_AFTER_SNAPSHOT: JsonObject = {
  action_type: "RELEASE_STALE_LOCK_AND_REQUEUE",
  incident_key: "SP-1001",
  active_locks: [],
  orders: [
    {
      order_number: "ORD-2026-1001",
      status: "ALLOCATED",
      assigned_warehouse_code: "WH-CHN-01",
    },
    {
      order_number: "ORD-2026-1002",
      status: "ALLOCATED",
      assigned_warehouse_code: "WH-CHN-01",
    },
  ],
};

export function createDryRunResponse(
  overrides: Partial<DryRunResponse> = {},
): DryRunResponse {
  return {
    incident_id: "incident-p1-lock",
    triage_run_id: "triage-run-1001",
    action_type: "RELEASE_STALE_LOCK_AND_REQUEUE",
    target_ids: ["WH-CHN-01:SKU-1001"],
    parameters: {
      warehouse_code: "WH-CHN-01",
      sku_code: "SKU-1001",
    },
    before_snapshot: DRY_RUN_BEFORE_SNAPSHOT,
    after_snapshot: DRY_RUN_AFTER_SNAPSHOT,
    rows_affected: 4,
    sql_summary:
      "Released one managed lock holder, requeued two orders, and refreshed the affected inventory projection.",
    approval_token: "signed.approval.token.sp-1001",
    expires_at: new Date(Date.now() + 10 * 60_000).toISOString(),
    ...overrides,
  };
}

export const DRY_RUN_RESPONSE: DryRunResponse = createDryRunResponse();

export const PATCH_APPLY_RESPONSE: PatchApplyResponse = {
  audit_id: "audit-patch-1001",
  status: "RESOLVED",
  after_snapshot: DRY_RUN_AFTER_SNAPSHOT,
};

export const RCA_MARKDOWN = `# Post-Incident RCA — SP-1001

## Summary
Allocation workers were blocked by a stale inventory row lock on WH-CHN-01 / SKU-1001.

## Timeline
- 11:54 UTC — Chaos Lab seeded a managed lock with a 120s TTL.
- 11:57 UTC — Two orders reached the allocation wait threshold.
- 11:58 UTC — Triage approved a typed lock-release remediation.
- 12:01 UTC — Operator approved the dry-run projection and resolved the incident.

## Evidence
- Diagnostic SQL: 2 probes returned 3 rows.
- Cited SOPs: SOP-DB-LOCK-001, SOP-INVENTORY-RECONCILE.

## Rollback
Re-acquire the lock boundary and restore prior statuses from the immutable audit snapshot.
`;

const EDI_RUNBOOK_CONTENT = `# SOP-EDI-003 — Malformed Partner EDI Payload and DLQ Replay

## Symptoms
- The EDI gateway emits \`edi.schema.validation_failed\`.
- \`integration_dlq\` contains FAILED rows with a non-empty \`validation_errors\` array.

## Remediation
1. Validate the partner's corrected values against the order-ingest schema.
2. Keep the original \`raw_payload\` unchanged and store only corrected fields in \`patched_payload\`.
3. Replay once. The transaction inserts the order and marks the DLQ row \`REPLAYED\`.

## Verification
- The DLQ row has a non-null \`replayed_order_id\`.
- Exactly one order exists for the external reference.
- Inventory allocation remains consistent.
`;

const LOCK_RUNBOOK_CONTENT = `# SOP-DB-LOCK-001 — Release Stale Allocation Locks

## Symptoms
- Orders remain in \`ALLOCATING\` behind a managed row lock.
- Allocation wait time exceeds the 90-second threshold.

## Remediation
1. Confirm the lock holder PID is managed by the Chaos Lab.
2. Verify no active pick wave is using the held SKU.
3. Release the lock and requeue every affected order in deterministic order.
4. Re-check ATP after the requeue completes.
`;

const INVENTORY_RUNBOOK_CONTENT = `# SOP-INV-002 — Reconcile Allocated Inventory Drift

## Symptoms
- Recorded allocated quantity exceeds on-hand stock.
- Available-to-promise is negative for an affected warehouse / SKU pair.

## Remediation
1. Treat \`inventory_ledger\` as the source of truth.
2. Recompute allocated quantities for the affected rows.
3. Repair the projection inside a dry-run before committing.
`;

export const DLQ_QTY_STRING_ENTRY: DlqEntry = {
  id: "dlq-qty-string",
  source_system: "PARTNER_ERP",
  idempotency_key: "dlq-inc03-qty-string",
  raw_payload: {
    order_number: "ORD-2026-2001",
    external_order_ref: "ERP-EXT-9001",
    customer_name: "Nisha Rao",
    ship_to_city: "Chennai",
    items: [{ sku_code: "SKU-1001", quantity: "five" }],
  },
  patched_payload: null,
  error_code: "EDI_SCHEMA_VALIDATION_FAILED",
  validation_errors: [
    {
      loc: ["items", 0, "quantity"],
      msg: "Input should be a valid integer",
      type: "int_parsing",
    },
  ],
  status: "FAILED",
  replayed_order_id: null,
  created_at: "2026-12-06T11:40:00.000Z",
  replayed_at: null,
};

export const DLQ_ENTRIES: readonly DlqEntry[] = [
  DLQ_QTY_STRING_ENTRY,
  {
    id: "dlq-unknown-sku",
    source_system: "PARTNER_ERP",
    idempotency_key: "dlq-inc03-unknown-sku",
    raw_payload: {
      order_number: "ORD-2026-2002",
      external_order_ref: "ERP-EXT-9002",
      customer_name: "Farhan Ali",
      ship_to_city: "Bengaluru",
      items: [{ sku_code: "SKU-9999", quantity: 2 }],
    },
    patched_payload: null,
    error_code: "EDI_SCHEMA_VALIDATION_FAILED",
    validation_errors: [
      {
        loc: ["items", 0, "sku_code"],
        msg: "Unknown SKU code",
        type: "value_error.unknown_sku",
      },
    ],
    status: "FAILED",
    replayed_order_id: null,
    created_at: "2026-12-06T11:38:00.000Z",
    replayed_at: null,
  },
  {
    id: "dlq-missing-city",
    source_system: "PARTNER_ERP",
    idempotency_key: "dlq-inc03-missing-city",
    raw_payload: {
      order_number: "ORD-2026-2003",
      external_order_ref: "ERP-EXT-9003",
      customer_name: "Meera Iyer",
      items: [{ sku_code: "SKU-1003", quantity: 1 }],
    },
    patched_payload: null,
    error_code: "EDI_SCHEMA_VALIDATION_FAILED",
    validation_errors: [
      {
        loc: ["ship_to_city"],
        msg: "Field required",
        type: "missing",
      },
    ],
    status: "FAILED",
    replayed_order_id: null,
    created_at: "2026-12-06T11:35:00.000Z",
    replayed_at: null,
  },
  {
    id: "dlq-replayed",
    source_system: "PARTNER_ERP",
    idempotency_key: "dlq-inc03-replayed",
    raw_payload: {
      order_number: "ORD-2026-2004",
      external_order_ref: "ERP-EXT-9004",
      customer_name: "Rhea Kapoor",
      ship_to_city: "Mumbai",
      items: [{ sku_code: "SKU-1008", quantity: 3 }],
    },
    patched_payload: {
      order_number: "ORD-2026-2004",
      external_order_ref: "ERP-EXT-9004",
      customer_name: "Rhea Kapoor",
      ship_to_city: "Mumbai",
      items: [{ sku_code: "SKU-1008", quantity: 3 }],
    },
    error_code: "EDI_SCHEMA_VALIDATION_FAILED",
    validation_errors: [],
    status: "REPLAYED",
    replayed_order_id: "order-replayed-2004",
    created_at: "2026-12-06T11:10:00.000Z",
    replayed_at: "2026-12-06T11:25:00.000Z",
  },
];

export function createReplayedDlqEntry(entry: DlqEntry): DlqEntry {
  return {
    ...entry,
    status: "REPLAYED",
    patched_payload: {
      ...entry.raw_payload,
      items: [{ sku_code: "SKU-1001", quantity: 5 }],
    },
    replayed_order_id: "order-replayed-2001",
    replayed_at: "2026-12-06T12:05:00.000Z",
  };
}

export const REPLAYED_DLQ_ENTRY: DlqEntry =
  createReplayedDlqEntry(DLQ_QTY_STRING_ENTRY);

export const RUNBOOKS: readonly Runbook[] = [
  {
    id: "runbook-edi-003",
    runbook_code: "SOP-EDI-003",
    title: "Malformed Partner EDI Payload and DLQ Replay",
    category: "Integrations",
    error_codes: [
      "EDI_SCHEMA_VALIDATION_FAILED",
      "DUPLICATE_EXTERNAL_ORDER_REF",
    ],
    content_markdown: EDI_RUNBOOK_CONTENT,
    updated_at: "2026-12-05T09:00:00.000Z",
  },
  {
    id: "runbook-db-lock-001",
    runbook_code: "SOP-DB-LOCK-001",
    title: "Release Stale Allocation Locks",
    category: "Database",
    error_codes: ["DB_LOCK_TIMEOUT"],
    content_markdown: LOCK_RUNBOOK_CONTENT,
    updated_at: "2026-12-04T15:30:00.000Z",
  },
  {
    id: "runbook-inv-002",
    runbook_code: "SOP-INV-002",
    title: "Reconcile Allocated Inventory Drift",
    category: "Inventory",
    error_codes: ["ATP_INVARIANT_BREACH"],
    content_markdown: INVENTORY_RUNBOOK_CONTENT,
    updated_at: "2026-12-03T10:15:00.000Z",
  },
];

export const RUNBOOK_SEARCH_RESULTS: readonly RunbookSearchResult[] = [
  {
    runbook_code: "SOP-EDI-003",
    title: "Malformed Partner EDI Payload and DLQ Replay",
    score: 0.94,
    content_markdown: EDI_RUNBOOK_CONTENT,
  },
  {
    runbook_code: "SOP-INV-002",
    title: "Reconcile Allocated Inventory Drift",
    score: 0.71,
    content_markdown: INVENTORY_RUNBOOK_CONTENT,
  },
];

export const AUDIT_LOGS: readonly PatchAuditLog[] = [
  {
    id: "audit-patch-1001",
    incident_id: "incident-p1-lock",
    incident_key: "SP-1001",
    triage_run_id: "triage-run-1001",
    action_type: "RELEASE_STALE_LOCK_AND_REQUEUE",
    executed_sql_summary:
      "Released one managed lock holder and requeued two ALLOCATING orders.",
    before_snapshot: {
      active_locks: [
        {
          pid: 4_812,
          warehouse_code: "WH-CHN-01",
          sku_code: "SKU-1001",
          age_seconds: 95,
        },
      ],
      orders: [
        {
          order_number: "ORD-2026-1001",
          status: "ALLOCATING",
          assigned_warehouse_code: "WH-CHN-01",
        },
        {
          order_number: "ORD-2026-1002",
          status: "ALLOCATING",
          assigned_warehouse_code: "WH-CHN-01",
        },
      ],
    },
    after_snapshot: {
      active_locks: [],
      orders: [
        {
          order_number: "ORD-2026-1001",
          status: "ALLOCATED",
          assigned_warehouse_code: "WH-CHN-01",
        },
        {
          order_number: "ORD-2026-1002",
          status: "ALLOCATED",
          assigned_warehouse_code: "WH-CHN-01",
        },
      ],
    },
    rollback_strategy:
      "Re-acquire the lock boundary and restore previous order statuses from the immutable audit snapshot.",
    operator_note:
      "Reviewed the rolled-back diff; lock holder PID 4812 confirmed before applying.",
    applied_at: "2026-12-06T12:02:00.000Z",
  },
  {
    id: "audit-patch-1002",
    incident_id: "incident-p2-atp",
    incident_key: "SP-1002",
    triage_run_id: "triage-run-1002",
    action_type: "RECONCILE_ALLOCATED_INVENTORY",
    executed_sql_summary:
      "Recomputed allocated quantities from active order items for WH-CHN-01 / SKU-1001.",
    before_snapshot: {
      inventory: [
        {
          warehouse_code: "WH-CHN-01",
          sku_code: "SKU-1001",
          allocated_qty: 14,
          available_to_promise: -4,
        },
      ],
    },
    after_snapshot: {
      inventory: [
        {
          warehouse_code: "WH-CHN-01",
          sku_code: "SKU-1001",
          allocated_qty: 10,
          available_to_promise: 0,
        },
      ],
    },
    rollback_strategy:
      "Restore the prior allocated quantity from the before-snapshot and re-run the ledger reconciliation.",
    operator_note:
      "ATP drift matched the active order items exactly; reconciliation approved.",
    applied_at: "2026-12-05T16:45:00.000Z",
  },
];
