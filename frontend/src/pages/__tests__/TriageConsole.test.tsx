import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { ApiError, apiClient } from "@/api/client";
import { TriageConsole } from "@/pages/TriageConsole";
import {
  createDryRunResponse,
  INCIDENT_DETAIL,
  INCIDENT_LOGS,
  PATCH_APPLY_RESPONSE,
  TRIAGE_RUN,
} from "@/test/fixtures";
import { renderWithProviders } from "@/test/render";

const TRIAGE_PATH = "/incidents/incident-p1-lock";

function pending<T>(): Promise<T> {
  return new Promise<T>(() => undefined);
}

function renderConsole(): ReturnType<typeof renderWithProviders> {
  return renderWithProviders(
    <Routes>
      <Route path="/incidents/:id" element={<TriageConsole />} />
    </Routes>,
    TRIAGE_PATH,
  );
}

function mockIncidentSurfaces(): void {
  vi.spyOn(apiClient, "getIncident").mockResolvedValue(INCIDENT_DETAIL);
  vi.spyOn(apiClient, "listIncidentLogs").mockResolvedValue(INCIDENT_LOGS);
}

function getSection(name: string): HTMLElement {
  const heading = screen.getByRole("heading", { name });
  const section = heading.closest("section");
  if (section === null) {
    throw new Error(`Expected a section for ${name}.`);
  }
  return section;
}

describe("TriageConsole", () => {
  it("renders incident evidence, the five-node stepper, and the locked apply gate", async () => {
    mockIncidentSurfaces();
    renderConsole();

    expect(
      await screen.findByRole("heading", {
        level: 1,
        name: "Inventory allocation lock contention",
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("SP-1001")).toBeInTheDocument();
    expect(screen.getByText("DB_LOCK_TIMEOUT")).toBeInTheDocument();

    for (const step of [
      "Collect context",
      "Run diagnostics",
      "Retrieve SOPs",
      "Synthesize plan",
      "Safety critic",
    ]) {
      expect(screen.getByText(step)).toBeInTheDocument();
    }

    expect(screen.getByRole("button", { name: "Run triage" })).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "Approve & Apply Patch" }),
    ).toBeDisabled();
    expect(screen.getByText("No rolled-back preview yet")).toBeInTheDocument();

    const logs = screen.getByRole("list", {
      name: "Correlated log timeline",
    });
    expect(within(logs).getAllByRole("listitem")).toHaveLength(4);
    expect(screen.getByText("SQL diagnostic tables")).toBeInTheDocument();
    expect(screen.getByText("Blast radius")).toBeInTheDocument();
  });

  it("runs triage and renders diagnostics, blast radius, plan, and cited SOPs", async () => {
    mockIncidentSurfaces();
    const runTriage = vi
      .spyOn(apiClient, "runTriage")
      .mockResolvedValue(TRIAGE_RUN);
    renderConsole();

    fireEvent.click(await screen.findByRole("button", { name: "Run triage" }));

    expect(await screen.findByText("Approved for dry-run")).toBeInTheDocument();
    expect(runTriage).toHaveBeenCalledWith("incident-p1-lock");

    const diagnostics = screen.getByRole("table", {
      name: "Stuck allocation orders diagnostic rows",
    });
    expect(within(diagnostics).getByText("ORD-2026-1001")).toBeInTheDocument();
    expect(screen.getByText("ATP drift scan")).toBeInTheDocument();
    expect(
      screen.getByText("Template requires an order_number parameter."),
    ).toBeInTheDocument();

    const blastRadius = getSection("Blast radius");
    expect(within(blastRadius).getByText("6")).toBeInTheDocument();
    expect(within(blastRadius).getByText("ORD-2026-1001")).toBeInTheDocument();
    expect(
      within(blastRadius).getByText("SLA breach imminent"),
    ).toBeInTheDocument();

    expect(
      screen.getByText("Release stale lock & requeue"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Safety critic / APPROVED_FOR_DRYRUN"),
    ).toBeInTheDocument();

    const sopSummary = screen.getByText("SOP-DB-LOCK-001").closest("summary");
    if (sopSummary === null) {
      throw new Error("Expected the cited SOP accordion summary.");
    }
    fireEvent.click(sopSummary);
    expect(
      await screen.findByText(/Confirm the lock holder PID/),
    ).toBeInTheDocument();

    expect(screen.getByRole("button", { name: "Run dry-run" })).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "Approve & Apply Patch" }),
    ).toBeDisabled();
  });

  it("runs the dry-run, previews the diff, and applies the signed patch", async () => {
    mockIncidentSurfaces();
    vi.spyOn(apiClient, "runTriage").mockResolvedValue(TRIAGE_RUN);
    const dryRun = vi
      .spyOn(apiClient, "dryRunIncident")
      .mockResolvedValue(createDryRunResponse());
    const applyPatch = vi
      .spyOn(apiClient, "applyPatch")
      .mockResolvedValue(PATCH_APPLY_RESPONSE);
    renderConsole();

    fireEvent.click(await screen.findByRole("button", { name: "Run triage" }));
    fireEvent.click(await screen.findByRole("button", { name: "Run dry-run" }));

    expect(await screen.findByText("Dry-run preview")).toBeInTheDocument();
    expect(dryRun).toHaveBeenCalledWith("incident-p1-lock");
    const diffTable = screen.getByRole("table", {
      name: "Dry-run before and after diff",
    });
    expect(diffTable).toBeInTheDocument();
    expect(within(diffTable).getByText("orders[0].status")).toBeInTheDocument();
    expect(within(diffTable).getAllByText("ALLOCATING")).toHaveLength(2);
    expect(within(diffTable).getAllByText("ALLOCATED")).toHaveLength(2);

    const applyButton = screen.getByRole("button", {
      name: "Approve & Apply Patch",
    });
    expect(applyButton).toBeEnabled();

    fireEvent.change(screen.getByLabelText("Operator note (optional)"), {
      target: { value: "Reviewed before/after rows." },
    });
    fireEvent.click(applyButton);

    expect(await screen.findByText("Patch applied")).toBeInTheDocument();
    await waitFor(() => {
      expect(applyPatch).toHaveBeenCalledWith("incident-p1-lock", {
        approval_token: "signed.approval.token.sp-1001",
        operator_note: "Reviewed before/after rows.",
      });
    });
    expect(screen.getByText(/audit-patch-1001/)).toBeInTheDocument();
  });

  it("shows a loading scaffold while incident evidence is pending", () => {
    vi.spyOn(apiClient, "getIncident").mockReturnValue(
      pending<typeof INCIDENT_DETAIL>(),
    );
    vi.spyOn(apiClient, "listIncidentLogs").mockReturnValue(
      pending<typeof INCIDENT_LOGS>(),
    );

    renderConsole();

    expect(screen.getByText("Loading incident evidence")).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", {
        level: 1,
        name: "Inventory allocation lock contention",
      }),
    ).not.toBeInTheDocument();
  });

  it("renders a retryable incident load failure", async () => {
    const incident = vi
      .spyOn(apiClient, "getIncident")
      .mockRejectedValueOnce(
        new ApiError({
          status: 404,
          code: "INCIDENT_NOT_FOUND",
          message: "Incident was not found.",
          details: {},
          correlationId: "req_incident_404",
        }),
      )
      .mockResolvedValueOnce(INCIDENT_DETAIL);
    vi.spyOn(apiClient, "listIncidentLogs").mockResolvedValue(INCIDENT_LOGS);

    renderConsole();

    expect(await screen.findByText("Incident unavailable")).toBeInTheDocument();
    expect(screen.getByText("INCIDENT_NOT_FOUND / HTTP 404")).toBeInTheDocument();
    expect(screen.getByText("correlation req_incident_404")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(
      await screen.findByRole("heading", {
        level: 1,
        name: "Inventory allocation lock contention",
      }),
    ).toBeInTheDocument();
    expect(incident).toHaveBeenCalledTimes(2);
  });

  it("surfaces a triage failure without losing incident evidence", async () => {
    mockIncidentSurfaces();
    vi.spyOn(apiClient, "runTriage").mockRejectedValue(
      new ApiError({
        status: 502,
        code: "LLM_PROVIDER_ERROR",
        message: "The triage model provider is unavailable.",
        details: {},
        correlationId: "req_triage_502",
      }),
    );
    renderConsole();

    fireEvent.click(await screen.findByRole("button", { name: "Run triage" }));

    expect(
      await screen.findByText("Triage pipeline failed"),
    ).toBeInTheDocument();
    expect(screen.getByText("LLM_PROVIDER_ERROR / HTTP 502")).toBeInTheDocument();
    expect(screen.getByText("correlation req_triage_502")).toBeInTheDocument();
    expect(screen.getByText("SP-1001")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Approve & Apply Patch" }),
    ).toBeDisabled();
  });

  it("shows an error state when correlated logs fail to load", async () => {
    vi.spyOn(apiClient, "getIncident").mockResolvedValue(INCIDENT_DETAIL);
    vi.spyOn(apiClient, "listIncidentLogs").mockRejectedValue(
      new ApiError({
        status: 500,
        code: "LOG_QUERY_FAILED",
        message: "Correlated logs could not be loaded.",
        details: {},
        correlationId: "req_logs_500",
      }),
    );

    renderConsole();

    expect(
      await screen.findByText("Correlated logs unavailable"),
    ).toBeInTheDocument();
    expect(screen.getByText("LOG_QUERY_FAILED / HTTP 500")).toBeInTheDocument();
    expect(
      screen.getByRole("heading", {
        level: 1,
        name: "Inventory allocation lock contention",
      }),
    ).toBeInTheDocument();
  });
});
