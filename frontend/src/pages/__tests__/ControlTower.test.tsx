import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ApiError, apiClient } from "@/api/client";
import { ControlTower } from "@/pages/ControlTower";
import { DASHBOARD_SUMMARY, INCIDENTS, INVENTORY } from "@/test/fixtures";
import { renderWithProviders } from "@/test/render";

function pending<T>(): Promise<T> {
  return new Promise<T>(() => undefined);
}

function getKpiCard(label: string): HTMLElement {
  const card = screen.getByText(label).closest("article");
  if (card === null) {
    throw new Error(`Expected a KPI card for ${label}.`);
  }
  return card;
}

function mockControlTowerData() {
  return {
    summary: vi
      .spyOn(apiClient, "getDashboardSummary")
      .mockResolvedValue(DASHBOARD_SUMMARY),
    incidents: vi.spyOn(apiClient, "listIncidents").mockResolvedValue(INCIDENTS),
    inventory: vi.spyOn(apiClient, "listInventory").mockResolvedValue(INVENTORY),
  };
}

describe("ControlTower", () => {
  it("renders KPI cards, the SLA queue, and the ATP matrix", async () => {
    mockControlTowerData();
    renderWithProviders(<ControlTower />);

    expect(await screen.findByText("Open P1")).toBeInTheDocument();
    expect(within(getKpiCard("Open P1")).getByText("2")).toBeInTheDocument();
    expect(within(getKpiCard("Open P2")).getByText("3")).toBeInTheDocument();
    expect(within(getKpiCard("SLA < 30m")).getByText("2")).toBeInTheDocument();
    expect(within(getKpiCard("Low ATP SKUs")).getByText("4")).toBeInTheDocument();
    expect(within(getKpiCard("DLQ Failed")).getByText("3")).toBeInTheDocument();

    expect(
      await screen.findByText("Inventory allocation lock contention"),
    ).toBeInTheDocument();
    expect(screen.getByText("SKU-1001")).toBeInTheDocument();
    expect(screen.getByText("Negative ATP")).toBeInTheDocument();
  });

  it("shows loading indicators while telemetry is pending", () => {
    vi.spyOn(apiClient, "getDashboardSummary").mockReturnValue(
      pending<typeof DASHBOARD_SUMMARY>(),
    );
    vi.spyOn(apiClient, "listIncidents").mockReturnValue(
      pending<typeof INCIDENTS>(),
    );
    vi.spyOn(apiClient, "listInventory").mockReturnValue(
      pending<typeof INVENTORY>(),
    );

    renderWithProviders(<ControlTower />);

    expect(
      screen.getByRole("region", { name: "Operating pressure" }),
    ).toHaveAttribute("aria-busy", "true");
    expect(screen.getByText("Awaiting telemetry")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Refresh control tower" }),
    ).toBeDisabled();
  });

  it("renders a correlation-tagged error and retries the failed query", async () => {
    vi.spyOn(apiClient, "getDashboardSummary").mockResolvedValue(
      DASHBOARD_SUMMARY,
    );
    vi.spyOn(apiClient, "listInventory").mockResolvedValue(INVENTORY);
    const incidents = vi
      .spyOn(apiClient, "listIncidents")
      .mockRejectedValueOnce(
        new ApiError({
          status: 500,
          code: "INCIDENT_QUERY_FAILED",
          message: "The incident queue could not be loaded.",
          details: {},
          correlationId: "req_error_123",
        }),
      )
      .mockResolvedValueOnce(INCIDENTS);

    renderWithProviders(<ControlTower />);

    expect(
      await screen.findByText("Incident queue unavailable"),
    ).toBeInTheDocument();
    expect(screen.getByText("INCIDENT_QUERY_FAILED / HTTP 500")).toBeInTheDocument();
    expect(screen.getByText("correlation req_error_123")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(
      await screen.findByText("Inventory allocation lock contention"),
    ).toBeInTheDocument();
    expect(incidents).toHaveBeenCalledTimes(2);
  });

  it("refetches all telemetry from the refresh control", async () => {
    const spies = mockControlTowerData();
    renderWithProviders(<ControlTower />);

    await screen.findByText("Open P1");
    expect(spies.summary).toHaveBeenCalledTimes(1);
    expect(spies.incidents).toHaveBeenCalledTimes(1);
    expect(spies.inventory).toHaveBeenCalledTimes(1);

    fireEvent.click(
      screen.getByRole("button", { name: "Refresh control tower" }),
    );

    await waitFor(() => {
      expect(spies.summary).toHaveBeenCalledTimes(2);
      expect(spies.incidents).toHaveBeenCalledTimes(2);
      expect(spies.inventory).toHaveBeenCalledTimes(2);
    });
  });
});
