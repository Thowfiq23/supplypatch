/**
 * Strict TypeScript mirrors of the FastAPI response contracts.
 *
 * These types intentionally model the JSON payloads (UUIDs and timestamps are
 * strings on the wire) so the browser client never relies on untyped data.
 */

export type IsoDateTime = string;
export type Uuid = string;

export type Severity = "P1" | "P2" | "P3";
export type IncidentStatus = "OPEN" | "TRIAGING" | "PATCH_READY" | "RESOLVED";
export type LogLevel = "DEBUG" | "INFO" | "WARNING" | "ERROR" | "CRITICAL";
export type OrderPriority = "EXPEDITED" | "HIGH" | "STANDARD";
export type OrderStatus =
  | "CREATED"
  | "ALLOCATING"
  | "ALLOCATED"
  | "BACKORDERED"
  | "SHIPPED"
  | "FAILED"
  | "CANCELLED";
export type DlqStatus = "FAILED" | "REPLAYED" | "DISCARDED";
export type CriticStatus = "APPROVED_FOR_DRYRUN" | "BLOCKED_UNSAFE";
export type DiagnosticStatus = "ok" | "failed" | "skipped";
export type BlastRadiusRole = "impact" | "context" | "alternative";
export type ChaosScenarioId = "INC-01" | "INC-02" | "INC-03" | "INC-04" | "INC-05";
export type ActionType =
  | "RELEASE_STALE_LOCK_AND_REQUEUE"
  | "RECONCILE_ALLOCATED_INVENTORY"
  | "PATCH_AND_REPLAY_DLQ"
  | "REROUTE_ORDER_WAREHOUSE"
  | "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE"
  | "MANUAL_ESCALATION_ONLY";

export type JsonPrimitive = string | number | boolean | null;
export type JsonValue = JsonPrimitive | JsonValue[] | { [key: string]: JsonValue };
export type JsonObject = Readonly<Record<string, JsonValue>>;
export type RemediationParameters = Record<string, string | number | boolean>;

export interface ApiErrorEnvelope {
  readonly error_code: string;
  readonly message: string;
  readonly details: Record<string, unknown>;
  readonly correlation_id: string | null;
}

export interface ValidationIssue {
  readonly loc?: readonly (string | number)[];
  readonly msg?: string;
  readonly type?: string;
  readonly [key: string]: unknown;
}

export interface ValidationErrorDetails {
  readonly errors: readonly ValidationIssue[];
}

export interface HealthCheck {
  readonly status: string;
  readonly [key: string]: unknown;
}

export interface HealthResponse {
  readonly status: "ok" | "degraded";
  readonly service: string;
  readonly version: string;
  readonly environment: string;
  readonly timestamp: IsoDateTime;
  readonly checks: Record<string, HealthCheck>;
}

export interface DashboardSummary {
  readonly generated_at: IsoDateTime;
  readonly open_p1: number;
  readonly open_p2: number;
  readonly open_p3: number;
  readonly total_open: number;
  readonly sla_breaching_soon: number;
  readonly low_atp_skus: number;
  readonly dlq_failed: number;
}

export interface Incident {
  readonly id: Uuid;
  readonly incident_key: string;
  readonly scenario_code: string | null;
  readonly title: string;
  readonly description: string;
  readonly severity: Severity;
  readonly status: IncidentStatus;
  readonly correlation_id: string;
  readonly error_code: string;
  readonly sla_due_at: IsoDateTime;
  readonly created_at: IsoDateTime;
  readonly resolved_at: IsoDateTime | null;
  readonly sla_remaining_seconds: number | null;
}

export interface IncidentLog {
  readonly id: number;
  readonly incident_id: Uuid | null;
  readonly correlation_id: string;
  readonly service: string;
  readonly level: LogLevel;
  readonly event: string;
  readonly message: string;
  readonly context_json: JsonObject;
  readonly created_at: IsoDateTime;
}

export interface IncidentDetail extends Incident {
  readonly logs: readonly IncidentLog[];
}

export interface Warehouse {
  readonly id: Uuid;
  readonly code: string;
  readonly name: string;
  readonly city: string;
  readonly region: string;
  readonly is_active: boolean;
  readonly created_at: IsoDateTime;
}

export interface Sku {
  readonly id: Uuid;
  readonly sku_code: string;
  readonly name: string;
  readonly category: string;
  readonly unit_price: string;
  readonly created_at: IsoDateTime;
}

export interface Inventory {
  readonly id: Uuid;
  readonly warehouse_id: Uuid;
  readonly warehouse_code: string;
  readonly warehouse_name: string;
  readonly warehouse_city: string;
  readonly sku_id: Uuid;
  readonly sku_code: string;
  readonly sku_name: string;
  readonly sku_category: string;
  readonly on_hand_qty: number;
  readonly allocated_qty: number;
  readonly available_to_promise: number;
  readonly safety_stock: number;
  readonly reorder_point: number;
  readonly is_low_stock: boolean;
  readonly version: number;
  readonly updated_at: IsoDateTime;
}

export interface OrderItem {
  readonly id: Uuid;
  readonly sku_id: Uuid;
  readonly sku_code: string;
  readonly sku_name: string;
  readonly ordered_qty: number;
  readonly allocated_qty: number;
}

export interface Order {
  readonly id: Uuid;
  readonly order_number: string;
  readonly external_order_ref: string | null;
  readonly customer_name: string;
  readonly ship_to_city: string;
  readonly assigned_warehouse_id: Uuid | null;
  readonly priority: OrderPriority;
  readonly status: OrderStatus;
  readonly sla_due_at: IsoDateTime;
  readonly created_at: IsoDateTime;
  readonly updated_at: IsoDateTime;
  readonly items: readonly OrderItem[];
}

export interface OrderItemCreate {
  readonly sku_code: string;
  readonly ordered_qty: number;
}

export interface CreateOrderRequest {
  readonly customer_name: string;
  readonly ship_to_city: string;
  readonly priority?: OrderPriority;
  readonly sla_due_at: IsoDateTime;
  readonly items: readonly OrderItemCreate[];
}

export interface OrderStatusUpdate {
  readonly status: OrderStatus;
}

export interface DlqEntry {
  readonly id: Uuid;
  readonly source_system: string;
  readonly idempotency_key: string;
  readonly raw_payload: JsonObject;
  readonly patched_payload: JsonObject | null;
  readonly error_code: string;
  readonly validation_errors: readonly ValidationIssue[];
  readonly status: DlqStatus;
  readonly replayed_order_id: Uuid | null;
  readonly created_at: IsoDateTime;
  readonly replayed_at: IsoDateTime | null;
}

export interface DlqReplayRequest {
  readonly patched_payload: JsonObject;
}

export interface Runbook {
  readonly id: Uuid;
  readonly runbook_code: string;
  readonly title: string;
  readonly category: string;
  readonly error_codes: readonly string[];
  readonly content_markdown: string;
  readonly updated_at: IsoDateTime;
}

export interface RunbookSearchResult {
  readonly runbook_code: string;
  readonly title: string;
  readonly score: number;
  readonly content_markdown: string;
}

export interface DiagnosticQueryRows {
  readonly columns: readonly string[];
  readonly rows: readonly JsonObject[];
  readonly row_count: number;
  readonly duration_ms: number;
  readonly truncated: boolean;
}

export interface DiagnosticQueryResult {
  readonly template_code: string;
  readonly title: string;
  readonly status: DiagnosticStatus;
  readonly blast_radius_role: BlastRadiusRole;
  readonly result: DiagnosticQueryRows | null;
  readonly error: string | null;
}

export interface DiagnosticReport {
  readonly scenario_code: string | null;
  readonly error_code: string | null;
  readonly queries: readonly DiagnosticQueryResult[];
  readonly blast_radius: BlastRadius;
}

export interface BlastRadius {
  readonly affected_order_ids: readonly string[];
  readonly affected_warehouses: readonly string[];
  readonly affected_skus: readonly string[];
  readonly impacted_units: number;
  readonly sla_breach_imminent: boolean;
}

export interface ProposedRemediation {
  readonly action_type: ActionType;
  readonly target_ids: readonly string[];
  readonly parameters: RemediationParameters;
  readonly explanation: string;
  readonly rollback_strategy: string;
}

export interface TriagePlanOutput {
  readonly root_cause: string;
  readonly contributing_factors: readonly string[];
  readonly cited_runbook_codes: readonly string[];
  readonly confidence_score: number;
  readonly remediation: ProposedRemediation;
  readonly customer_rca_markdown: string;
}

export interface TriageNodeTrace {
  readonly node: string;
  readonly status: "completed" | "failed";
  readonly duration_ms: number;
}

export interface TriageRun {
  readonly id: Uuid;
  readonly incident_id: Uuid;
  readonly llm_provider: "groq" | "mock";
  readonly llm_model: string;
  readonly diagnostic_results: DiagnosticReport;
  readonly blast_radius: BlastRadius;
  readonly retrieved_runbooks: readonly RunbookSearchResult[];
  readonly triage_plan: TriagePlanOutput;
  readonly critic_status: CriticStatus;
  readonly critic_notes: string;
  readonly duration_ms: number;
  readonly created_at: IsoDateTime;
  readonly trace: readonly TriageNodeTrace[];
}

export interface DryRunResponse {
  readonly incident_id: Uuid;
  readonly triage_run_id: Uuid;
  readonly action_type: ActionType;
  readonly target_ids: readonly string[];
  readonly parameters: RemediationParameters;
  readonly before_snapshot: JsonObject;
  readonly after_snapshot: JsonObject;
  readonly rows_affected: number;
  readonly sql_summary: string;
  readonly approval_token: string;
  readonly expires_at: IsoDateTime;
}

export interface ApplyPatchRequest {
  readonly approval_token: string;
  readonly operator_note?: string;
}

export interface PatchApplyResponse {
  readonly audit_id: Uuid;
  readonly status: "RESOLVED";
  readonly after_snapshot: JsonObject;
}

export interface PatchAuditLog {
  readonly id: Uuid;
  readonly incident_id: Uuid;
  readonly incident_key: string;
  readonly triage_run_id: Uuid | null;
  readonly action_type: ActionType;
  readonly executed_sql_summary: string;
  readonly before_snapshot: JsonObject;
  readonly after_snapshot: JsonObject;
  readonly rollback_strategy: string;
  readonly operator_note: string;
  readonly applied_at: IsoDateTime;
}

export interface ChaosTriggerResponse {
  readonly scenario_id: ChaosScenarioId;
  readonly incident_id: Uuid;
  readonly incident_key: string;
  readonly status: "INJECTED";
  readonly summary: string;
  readonly details: JsonObject;
}

export interface ChaosResetResponse {
  readonly status: "RESET";
  readonly restored_inventory_rows: number;
  readonly removed_orders: number;
  readonly cleared_dlq_rows: number;
  readonly cleared_incident_logs: number;
  readonly cleared_triage_runs: number;
}
