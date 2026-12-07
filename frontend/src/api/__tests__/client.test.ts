import { describe, expect, it, vi, type Mock } from "vitest";

import {
  ApiError,
  createApiClient,
  DEFAULT_API_BASE_URL,
  type FetchLike,
} from "@/api/client";
import {
  CHAOS_RESET_RESPONSE,
  CHAOS_TRIGGER_RESPONSE,
  DRY_RUN_RESPONSE,
  REPLAYED_DLQ_ENTRY,
  TRIAGE_RUN,
} from "@/test/fixtures";
import type { DashboardSummary, Incident } from "@/types/api";

function jsonResponse(body: unknown, init: ResponseInit = {}): Response {
  const headers = new Headers(init.headers);
  headers.set("Content-Type", "application/json");
  return new Response(JSON.stringify(body), { ...init, headers });
}

async function captureApiError(promise: Promise<unknown>): Promise<ApiError> {
  try {
    await promise;
  } catch (error) {
    if (error instanceof ApiError) {
      return error;
    }
    throw error;
  }

  throw new Error("Expected the API request to reject with ApiError.");
}

function firstRequest(
  fetchMock: Mock<FetchLike>,
): readonly [RequestInfo | URL, RequestInit?] {
  const call = fetchMock.mock.calls[0];
  if (call === undefined) {
    throw new Error("Expected the fetch mock to have been called.");
  }
  return call;
}

const SAMPLE_INCIDENT: Incident = {
  id: "8f14e45f-ea3c-4d1a-9f2b-19f5a5a5a5a5",
  incident_key: "INC-2026-0001",
  scenario_code: "INC-01",
  title: "Inventory allocation lock contention",
  description: "Orders are stuck in ALLOCATING behind a stale row lock.",
  severity: "P1",
  status: "OPEN",
  correlation_id: "req_seed_001",
  error_code: "DB_LOCK_TIMEOUT",
  sla_due_at: "2026-12-06T12:30:00Z",
  created_at: "2026-12-06T12:00:00Z",
  resolved_at: null,
  sla_remaining_seconds: 1_800,
};

describe("createApiClient", () => {
  it("uses the configured base URL and propagates a correlation ID", async () => {
    const fetchMock = vi.fn<FetchLike>().mockResolvedValue(
      jsonResponse([SAMPLE_INCIDENT]),
    );
    const client = createApiClient({
      baseUrl: "http://api.supplypatch.test/api/v1/",
      fetchImpl: fetchMock,
      correlationIdFactory: () => "req_test_123",
    });

    const incidents = await client.listIncidents({ status: "OPEN", limit: 25 });

    expect(incidents).toEqual([SAMPLE_INCIDENT]);
    const [url, init] = firstRequest(fetchMock);
    expect(url).toBe(
      "http://api.supplypatch.test/api/v1/incidents?status=OPEN&limit=25",
    );
    expect(init?.method).toBe("GET");
    const headers = new Headers(init?.headers);
    expect(headers.get("X-Correlation-ID")).toBe("req_test_123");
    expect(headers.get("Accept")).toBe("application/json");
  });

  it("parses the backend error envelope and server correlation ID", async () => {
    const fetchMock = vi.fn<FetchLike>().mockResolvedValue(
      jsonResponse(
        {
          error_code: "INCIDENT_NOT_FOUND",
          message: "Incident not found.",
          details: { incident_id: "missing" },
          correlation_id: "req_server_456",
        },
        { status: 404 },
      ),
    );
    const client = createApiClient({
      baseUrl: "http://api.supplypatch.test/api/v1",
      fetchImpl: fetchMock,
      correlationIdFactory: () => "req_client_123",
    });

    const error = await captureApiError(client.getIncident("missing"));

    expect(error.name).toBe("ApiError");
    expect(error.status).toBe(404);
    expect(error.code).toBe("INCIDENT_NOT_FOUND");
    expect(error.message).toBe("Incident not found.");
    expect(error.details).toEqual({ incident_id: "missing" });
    expect(error.correlationId).toBe("req_server_456");
  });

  it("falls back to the request correlation ID for unstructured errors", async () => {
    const fetchMock = vi.fn<FetchLike>().mockResolvedValue(
      new Response("<html>Bad gateway</html>", {
        status: 502,
        statusText: "Bad Gateway",
        headers: { "Content-Type": "text/html" },
      }),
    );
    const client = createApiClient({
      baseUrl: "http://api.supplypatch.test/api/v1",
      fetchImpl: fetchMock,
      correlationIdFactory: () => "req_client_789",
    });

    const error = await captureApiError(client.getDashboardSummary());

    expect(error.status).toBe(502);
    expect(error.code).toBe("HTTP_502");
    expect(error.message).toBe("Bad Gateway");
    expect(error.details).toEqual({});
    expect(error.correlationId).toBe("req_client_789");
  });

  it("normalizes transport failures into a network ApiError", async () => {
    const fetchMock = vi
      .fn<FetchLike>()
      .mockRejectedValue(new TypeError("fetch failed"));
    const client = createApiClient({
      baseUrl: "http://api.supplypatch.test/api/v1",
      fetchImpl: fetchMock,
      correlationIdFactory: () => "req_network_000",
    });

    const error = await captureApiError(client.getDashboardSummary());

    expect(error.status).toBe(0);
    expect(error.code).toBe("NETWORK_ERROR");
    expect(error.correlationId).toBe("req_network_000");
    expect(error.cause).toBeInstanceOf(TypeError);
  });

  it("sends JSON bodies for mutations and omits empty query values", async () => {
    const summary: DashboardSummary = {
      generated_at: "2026-12-06T12:00:00Z",
      open_p1: 1,
      open_p2: 2,
      open_p3: 0,
      total_open: 3,
      sla_breaching_soon: 1,
      low_atp_skus: 2,
      dlq_failed: 0,
    };
    const fetchMock = vi
      .fn<FetchLike>()
      .mockImplementation(() => Promise.resolve(jsonResponse(summary)));
    const client = createApiClient({
      baseUrl: "http://api.supplypatch.test/api/v1",
      fetchImpl: fetchMock,
      correlationIdFactory: () => "req_mutation_001",
    });

    await client.applyPatch("incident-1", {
      approval_token: "signed-token",
      operator_note: "Requeued the stale lock.",
    });
    await client.listInventory({
      warehouseCode: "WH-CHN-01",
      lowStockOnly: false,
    });

    const [mutationUrl, mutationInit] = firstRequest(fetchMock);
    expect(mutationUrl).toBe(
      "http://api.supplypatch.test/api/v1/incidents/incident-1/apply-patch",
    );
    expect(mutationInit?.method).toBe("POST");
    const mutationHeaders = new Headers(mutationInit?.headers);
    expect(mutationHeaders.get("Content-Type")).toBe("application/json");
    expect(mutationInit?.body).toBe(
      JSON.stringify({
        approval_token: "signed-token",
        operator_note: "Requeued the stale lock.",
      }),
    );

    const queryCall = fetchMock.mock.calls[1];
    if (queryCall === undefined) {
      throw new Error("Expected the inventory request to be issued.");
    }
    expect(queryCall[0]).toBe(
      "http://api.supplypatch.test/api/v1/inventory?warehouse_code=WH-CHN-01&low_stock_only=false",
    );
  });

  it("preserves a caller-supplied Accept header for RCA downloads", async () => {
    const fetchMock = vi
      .fn<FetchLike>()
      .mockResolvedValue(new Response("# RCA", { status: 200 }));
    const client = createApiClient({
      baseUrl: "http://api.supplypatch.test/api/v1",
      fetchImpl: fetchMock,
    });

    const report = await client.getIncidentRca("incident-1");

    expect(report).toBe("# RCA");
    const [, init] = firstRequest(fetchMock);
    const headers = new Headers(init?.headers);
    expect(headers.get("Accept")).toBe("text/markdown");
    expect(headers.get("X-Correlation-ID")).toBeDefined();
  });

  it("fetches the Control Tower dashboard summary", async () => {
    const summary: DashboardSummary = {
      generated_at: "2026-12-06T12:00:00Z",
      open_p1: 2,
      open_p2: 3,
      open_p3: 0,
      total_open: 5,
      sla_breaching_soon: 2,
      low_atp_skus: 4,
      dlq_failed: 3,
    };
    const fetchMock = vi
      .fn<FetchLike>()
      .mockResolvedValue(jsonResponse(summary));
    const client = createApiClient({
      baseUrl: "http://api.supplypatch.test/api/v1",
      fetchImpl: fetchMock,
      correlationIdFactory: () => "req_dashboard_001",
    });

    const result = await client.getDashboardSummary();

    expect(result).toEqual(summary);
    const [url] = firstRequest(fetchMock);
    expect(url).toBe("http://api.supplypatch.test/api/v1/dashboard/summary");
  });

  it("posts triage and dry-run commands with encoded incident identifiers", async () => {
    const fetchMock = vi
      .fn<FetchLike>()
      .mockResolvedValueOnce(jsonResponse(TRIAGE_RUN))
      .mockResolvedValueOnce(jsonResponse(DRY_RUN_RESPONSE));
    const client = createApiClient({
      baseUrl: "http://api.supplypatch.test/api/v1",
      fetchImpl: fetchMock,
      correlationIdFactory: () => "req_triage_001",
    });

    const triage = await client.runTriage("incident/1001");
    const dryRun = await client.dryRunIncident("incident/1001");

    expect(triage).toEqual(TRIAGE_RUN);
    expect(dryRun).toEqual(DRY_RUN_RESPONSE);

    const triageCall = fetchMock.mock.calls[0];
    const dryRunCall = fetchMock.mock.calls[1];
    if (triageCall === undefined || dryRunCall === undefined) {
      throw new Error("Expected both triage requests to be issued.");
    }

    expect(triageCall[0]).toBe(
      "http://api.supplypatch.test/api/v1/incidents/incident%2F1001/triage",
    );
    expect(triageCall[1]?.method).toBe("POST");
    expect(triageCall[1]?.body).toBeUndefined();

    expect(dryRunCall[0]).toBe(
      "http://api.supplypatch.test/api/v1/incidents/incident%2F1001/dry-run",
    );
    expect(dryRunCall[1]?.method).toBe("POST");
    expect(dryRunCall[1]?.body).toBeUndefined();
  });

  it("posts chaos trigger and reset commands without a request body", async () => {
    const fetchMock = vi
      .fn<FetchLike>()
      .mockResolvedValueOnce(jsonResponse(CHAOS_TRIGGER_RESPONSE))
      .mockResolvedValueOnce(jsonResponse(CHAOS_RESET_RESPONSE));
    const client = createApiClient({
      baseUrl: "http://api.supplypatch.test/api/v1",
      fetchImpl: fetchMock,
      correlationIdFactory: () => "req_chaos_001",
    });

    await client.triggerChaos("INC-01");
    await client.resetChaos();

    const triggerCall = fetchMock.mock.calls[0];
    const resetCall = fetchMock.mock.calls[1];
    if (triggerCall === undefined || resetCall === undefined) {
      throw new Error("Expected both chaos requests to be issued.");
    }

    expect(triggerCall[0]).toBe(
      "http://api.supplypatch.test/api/v1/chaos/trigger/INC-01",
    );
    expect(triggerCall[1]?.method).toBe("POST");
    expect(triggerCall[1]?.body).toBeUndefined();

    expect(resetCall[0]).toBe(
      "http://api.supplypatch.test/api/v1/chaos/reset",
    );
    expect(resetCall[1]?.method).toBe("POST");
    expect(resetCall[1]?.body).toBeUndefined();
  });

  it("posts a patched partner payload to the idempotent DLQ replay route", async () => {
    const fetchMock = vi
      .fn<FetchLike>()
      .mockResolvedValue(jsonResponse(REPLAYED_DLQ_ENTRY));
    const client = createApiClient({
      baseUrl: "http://api.supplypatch.test/api/v1",
      fetchImpl: fetchMock,
      correlationIdFactory: () => "req_dlq_replay_001",
    });
    const request = {
      patched_payload: {
        order_number: "ORD-2026-2001",
        external_order_ref: "ERP-EXT-9001",
        customer_name: "Nisha Rao",
        ship_to_city: "Chennai",
        items: [{ sku_code: "SKU-1001", quantity: 5 }],
      },
    };

    const replayed = await client.replayDlqEntry("dlq-qty-string", request);

    expect(replayed).toEqual(REPLAYED_DLQ_ENTRY);
    const [url, init] = firstRequest(fetchMock);
    expect(url).toBe(
      "http://api.supplypatch.test/api/v1/dlq/dlq-qty-string/replay",
    );
    expect(init?.method).toBe("POST");
    expect(new Headers(init?.headers).get("Content-Type")).toBe(
      "application/json",
    );
    expect(init?.body).toBe(JSON.stringify(request));
  });

  it("defaults to the local API base URL", () => {
    expect(DEFAULT_API_BASE_URL).toBe("http://localhost:8000/api/v1");
  });
});
