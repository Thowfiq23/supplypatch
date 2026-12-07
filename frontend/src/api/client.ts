/**
 * Typed fetch client for the SupplyPatch FastAPI surface.
 *
 * Every request carries an ``X-Correlation-ID`` header, and every non-2xx
 * response is normalized into an {@link ApiError} built from the backend's
 * standard error envelope.
 */

import type {
  ApiErrorEnvelope,
  ApplyPatchRequest,
  ChaosResetResponse,
  ChaosScenarioId,
  ChaosTriggerResponse,
  CreateOrderRequest,
  DashboardSummary,
  DlqEntry,
  DlqReplayRequest,
  DlqStatus,
  DryRunResponse,
  Incident,
  IncidentDetail,
  IncidentLog,
  IncidentStatus,
  Inventory,
  JsonObject,
  Order,
  OrderStatus,
  OrderStatusUpdate,
  PatchApplyResponse,
  PatchAuditLog,
  Runbook,
  RunbookSearchResult,
  TriageRun,
  Warehouse,
} from "@/types/api";

const DEFAULT_API_BASE_URL = "http://localhost:8000/api/v1";

export type FetchLike = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
export type CorrelationIdFactory = () => string;
export type QueryValue = string | number | boolean | null | undefined;
export type HttpMethod = "GET" | "POST" | "PATCH" | "DELETE";

export interface ApiClientOptions {
  readonly baseUrl?: string;
  readonly fetchImpl?: FetchLike;
  readonly correlationIdFactory?: CorrelationIdFactory;
}

export interface ApiRequestOptions {
  readonly method?: HttpMethod;
  readonly body?: unknown;
  readonly query?: Readonly<Record<string, QueryValue>>;
  readonly signal?: AbortSignal;
  readonly headers?: HeadersInit;
  readonly correlationId?: string;
}

interface ApiErrorInit {
  readonly status: number;
  readonly code: string;
  readonly message: string;
  readonly details: Record<string, unknown>;
  readonly correlationId: string | null;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;
  readonly correlationId: string | null;

  constructor(init: ApiErrorInit, options?: ErrorOptions) {
    super(init.message, options);
    this.name = "ApiError";
    this.status = init.status;
    this.code = init.code;
    this.details = init.details;
    this.correlationId = init.correlationId;
  }
}

function normalizeBaseUrl(value: string): string {
  return value.replace(/\/+$/, "");
}

function createCorrelationId(): string {
  // ``randomUUID`` is available in every browser supported by Vite 6 and in
  // Node's test environment. The value is an opaque request ID, never a secret.
  return `req_${globalThis.crypto.randomUUID()}`;
}

function withQuery(
  path: string,
  query: Readonly<Record<string, QueryValue>> | undefined,
): string {
  if (query === undefined) {
    return path;
  }

  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === "") {
      continue;
    }
    params.set(key, String(value));
  }

  const serialized = params.toString();
  return serialized.length > 0 ? `${path}?${serialized}` : path;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isApiErrorEnvelope(value: unknown): value is ApiErrorEnvelope {
  if (!isRecord(value)) {
    return false;
  }

  const correlationId = value.correlation_id;
  return (
    typeof value.error_code === "string" &&
    typeof value.message === "string" &&
    isRecord(value.details) &&
    (correlationId === null || typeof correlationId === "string")
  );
}

async function parseApiError(
  response: Response,
  requestCorrelationId: string,
): Promise<ApiError> {
  const responseCorrelationId =
    response.headers.get("x-correlation-id") ?? requestCorrelationId;

  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }

  if (isApiErrorEnvelope(payload)) {
    return new ApiError({
      status: response.status,
      code: payload.error_code,
      message: payload.message,
      details: payload.details,
      correlationId: payload.correlation_id ?? responseCorrelationId,
    });
  }

  return new ApiError({
    status: response.status,
    code: `HTTP_${response.status}`,
    message: response.statusText || `Request failed with status ${response.status}.`,
    details: {},
    correlationId: responseCorrelationId,
  });
}

function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException || error instanceof Error) &&
    error.name === "AbortError"
  );
}

interface PreparedRequest {
  readonly response: Response;
  readonly correlationId: string;
}

function createApiClient(options: ApiClientOptions = {}): {
  readonly getDashboardSummary: () => Promise<DashboardSummary>;
  readonly listIncidents: (params?: {
    readonly status?: IncidentStatus;
    readonly limit?: number;
  }) => Promise<readonly Incident[]>;
  readonly getIncident: (
    incidentId: string,
    params?: { readonly limit?: number },
  ) => Promise<IncidentDetail>;
  readonly listIncidentLogs: (
    incidentId: string,
    params?: { readonly limit?: number },
  ) => Promise<readonly IncidentLog[]>;
  readonly runTriage: (incidentId: string) => Promise<TriageRun>;
  readonly dryRunIncident: (incidentId: string) => Promise<DryRunResponse>;
  readonly applyPatch: (
    incidentId: string,
    payload: ApplyPatchRequest,
  ) => Promise<PatchApplyResponse>;
  readonly getIncidentRca: (incidentId: string) => Promise<string>;
  readonly listWarehouses: (params?: {
    readonly limit?: number;
  }) => Promise<readonly Warehouse[]>;
  readonly listInventory: (params?: {
    readonly warehouseCode?: string;
    readonly skuCode?: string;
    readonly lowStockOnly?: boolean;
    readonly limit?: number;
  }) => Promise<readonly Inventory[]>;
  readonly listOrders: (params?: {
    readonly status?: OrderStatus;
    readonly limit?: number;
  }) => Promise<readonly Order[]>;
  readonly getOrder: (orderId: string) => Promise<Order>;
  readonly createOrder: (payload: CreateOrderRequest) => Promise<Order>;
  readonly updateOrderStatus: (
    orderId: string,
    payload: OrderStatusUpdate,
  ) => Promise<Order>;
  readonly listDlqEntries: (params?: {
    readonly status?: DlqStatus;
    readonly limit?: number;
  }) => Promise<readonly DlqEntry[]>;
  readonly getDlqEntry: (dlqId: string) => Promise<DlqEntry>;
  readonly replayDlqEntry: (
    dlqId: string,
    payload: DlqReplayRequest,
  ) => Promise<DlqEntry>;
  readonly listRunbooks: (params?: {
    readonly limit?: number;
  }) => Promise<readonly Runbook[]>;
  readonly searchRunbooks: (params: {
    readonly query: string;
    readonly errorCode?: string;
    readonly limit?: number;
  }) => Promise<readonly RunbookSearchResult[]>;
  readonly listAuditLogs: (params?: {
    readonly incidentId?: string;
    readonly limit?: number;
  }) => Promise<readonly PatchAuditLog[]>;
  readonly triggerChaos: (scenarioId: ChaosScenarioId) => Promise<ChaosTriggerResponse>;
  readonly resetChaos: () => Promise<ChaosResetResponse>;
} {
  const baseUrl = normalizeBaseUrl(
    options.baseUrl ?? import.meta.env.VITE_API_BASE_URL ?? DEFAULT_API_BASE_URL,
  );
  const fetchImpl: FetchLike =
    options.fetchImpl ?? ((input, init) => globalThis.fetch(input, init));
  const correlationIdFactory = options.correlationIdFactory ?? createCorrelationId;

  async function performRequest(
    path: string,
    requestOptions: ApiRequestOptions = {},
  ): Promise<PreparedRequest> {
    const correlationId = requestOptions.correlationId ?? correlationIdFactory();
    const headers = new Headers(requestOptions.headers);
    if (!headers.has("Accept")) {
      headers.set("Accept", "application/json");
    }
    headers.set("X-Correlation-ID", correlationId);

    let body: string | undefined;
    if (requestOptions.body !== undefined) {
      headers.set("Content-Type", "application/json");
      body = JSON.stringify(requestOptions.body);
    }

    let response: Response;
    try {
      response = await fetchImpl(`${baseUrl}${withQuery(path, requestOptions.query)}`, {
        method: requestOptions.method ?? "GET",
        headers,
        body,
        signal: requestOptions.signal,
      });
    } catch (error) {
      if (isAbortError(error)) {
        throw error;
      }
      throw new ApiError(
        {
          status: 0,
          code: "NETWORK_ERROR",
          message: "Unable to reach the SupplyPatch API.",
          details: {},
          correlationId,
        },
        { cause: error },
      );
    }

    if (!response.ok) {
      throw await parseApiError(response, correlationId);
    }

    return { response, correlationId };
  }

  async function requestJson<ResponseBody>(
    path: string,
    requestOptions: ApiRequestOptions = {},
  ): Promise<ResponseBody> {
    const { response, correlationId } = await performRequest(path, requestOptions);

    if (response.status === 204) {
      return undefined as ResponseBody;
    }

    const contentType = response.headers.get("content-type") ?? "";
    if (!contentType.includes("application/json")) {
      throw new ApiError({
        status: response.status,
        code: "INVALID_RESPONSE",
        message: "The SupplyPatch API returned an unexpected response format.",
        details: { content_type: contentType },
        correlationId,
      });
    }

    // Pydantic validates these contracts at the backend boundary. The client
    // keeps the published wire shape rather than inventing a second schema.
    const payload: unknown = await response.json();
    return payload as ResponseBody;
  }

  async function requestText(
    path: string,
    requestOptions: ApiRequestOptions = {},
  ): Promise<string> {
    const { response } = await performRequest(path, requestOptions);
    return response.text();
  }

  const incidentPath = (incidentId: string): string =>
    `/incidents/${encodeURIComponent(incidentId)}`;
  const orderPath = (orderId: string): string => `/orders/${encodeURIComponent(orderId)}`;
  const dlqPath = (dlqId: string): string => `/dlq/${encodeURIComponent(dlqId)}`;

  return {
    getDashboardSummary: () => requestJson<DashboardSummary>("/dashboard/summary"),
    listIncidents: (params = {}) =>
      requestJson<readonly Incident[]>("/incidents", {
        query: { status: params.status, limit: params.limit },
      }),
    getIncident: (incidentId, params = {}) =>
      requestJson<IncidentDetail>(incidentPath(incidentId), {
        query: { limit: params.limit },
      }),
    listIncidentLogs: (incidentId, params = {}) =>
      requestJson<readonly IncidentLog[]>(`${incidentPath(incidentId)}/logs`, {
        query: { limit: params.limit },
      }),
    runTriage: (incidentId) =>
      requestJson<TriageRun>(`${incidentPath(incidentId)}/triage`, { method: "POST" }),
    dryRunIncident: (incidentId) =>
      requestJson<DryRunResponse>(`${incidentPath(incidentId)}/dry-run`, {
        method: "POST",
      }),
    applyPatch: (incidentId, payload) =>
      requestJson<PatchApplyResponse>(`${incidentPath(incidentId)}/apply-patch`, {
        method: "POST",
        body: payload,
      }),
    getIncidentRca: (incidentId) =>
      requestText(`${incidentPath(incidentId)}/rca`, {
        headers: { Accept: "text/markdown" },
      }),
    listWarehouses: (params = {}) =>
      requestJson<readonly Warehouse[]>("/warehouses", {
        query: { limit: params.limit },
      }),
    listInventory: (params = {}) =>
      requestJson<readonly Inventory[]>("/inventory", {
        query: {
          warehouse_code: params.warehouseCode,
          sku_code: params.skuCode,
          low_stock_only: params.lowStockOnly,
          limit: params.limit,
        },
      }),
    listOrders: (params = {}) =>
      requestJson<readonly Order[]>("/orders", {
        query: { status: params.status, limit: params.limit },
      }),
    getOrder: (orderId) => requestJson<Order>(orderPath(orderId)),
    createOrder: (payload) =>
      requestJson<Order>("/orders", { method: "POST", body: payload }),
    updateOrderStatus: (orderId, payload) =>
      requestJson<Order>(`${orderPath(orderId)}/status`, {
        method: "PATCH",
        body: payload,
      }),
    listDlqEntries: (params = {}) =>
      requestJson<readonly DlqEntry[]>("/dlq", {
        query: { status: params.status, limit: params.limit },
      }),
    getDlqEntry: (dlqId) => requestJson<DlqEntry>(dlqPath(dlqId)),
    replayDlqEntry: (dlqId, payload) =>
      requestJson<DlqEntry>(`${dlqPath(dlqId)}/replay`, {
        method: "POST",
        body: payload,
      }),
    listRunbooks: (params = {}) =>
      requestJson<readonly Runbook[]>("/runbooks", {
        query: { limit: params.limit },
      }),
    searchRunbooks: (params) =>
      requestJson<readonly RunbookSearchResult[]>("/runbooks/search", {
        query: {
          q: params.query,
          error_code: params.errorCode,
          limit: params.limit,
        },
      }),
    listAuditLogs: (params = {}) =>
      requestJson<readonly PatchAuditLog[]>("/audit-logs", {
        query: { incident_id: params.incidentId, limit: params.limit },
      }),
    triggerChaos: (scenarioId) =>
      requestJson<ChaosTriggerResponse>(`/chaos/trigger/${encodeURIComponent(scenarioId)}`, {
        method: "POST",
      }),
    resetChaos: () =>
      requestJson<ChaosResetResponse>("/chaos/reset", { method: "POST" }),
  };
}

export type ApiClient = ReturnType<typeof createApiClient>;

export const apiClient: ApiClient = createApiClient();

export { createApiClient, DEFAULT_API_BASE_URL };

// Keep the JSON object type in the public client module for consumers that
// narrow snapshots without importing the whole API type surface.
export type { JsonObject };
