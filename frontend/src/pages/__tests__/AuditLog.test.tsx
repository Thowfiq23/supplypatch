import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ApiError, apiClient } from "@/api/client";
import { AuditLog } from "@/pages/AuditLog";
import { AUDIT_LOGS } from "@/test/fixtures";
import { renderWithProviders } from "@/test/render";
import type { PatchAuditLog } from "@/types/api";

function pending<T>(): Promise<T> {
  return new Promise<T>(() => undefined);
}

describe("AuditLog", () => {
  it("renders the immutable ledger, operator note, rollback plan, and snapshot diff", async () => {
    vi.spyOn(apiClient, "listAuditLogs").mockResolvedValue(AUDIT_LOGS);

    renderWithProviders(<AuditLog />);

    expect(
      await screen.findByRole("heading", {
        level: 1,
        name: "Every patch, permanently on record.",
      }),
    ).toBeInTheDocument();
    expect(await screen.findByText("2 patches / 2 incidents")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /SP-1001/ }),
    ).toHaveAttribute("aria-current", "true");
    expect(
      screen.getByRole("heading", {
        level: 2,
        name: "SP-1001 / RELEASE_STALE_LOCK_AND_REQUEUE",
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("Immutable")).toBeInTheDocument();
    expect(
      screen.getByText(/lock holder PID 4812 confirmed/),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Re-acquire the lock boundary/),
    ).toBeInTheDocument();

    const diff = screen.getByRole("table", {
      name: "Audit before and after diff",
    });
    expect(within(diff).getByText("orders[0].status")).toBeInTheDocument();
    expect(within(diff).getAllByText("ALLOCATING").length).toBeGreaterThan(0);
    expect(within(diff).getAllByText("ALLOCATED").length).toBeGreaterThan(0);
  });

  it("filters by search text and action type, switching the selected row", async () => {
    vi.spyOn(apiClient, "listAuditLogs").mockResolvedValue(AUDIT_LOGS);
    renderWithProviders(<AuditLog />);

    fireEvent.change(
      await screen.findByLabelText("Search incident, action, or note"),
      { target: { value: "reconciliation approved" } },
    );

    expect(
      screen.getByRole("heading", {
        level: 2,
        name: "SP-1002 / RECONCILE_ALLOCATED_INVENTORY",
      }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /SP-1001/ }),
    ).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Action type"), {
      target: { value: "RELEASE_STALE_LOCK_AND_REQUEUE" },
    });

    expect(
      screen.getByText("No patch matches this filter"),
    ).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Search incident, action, or note"), {
      target: { value: "" },
    });

    expect(
      await screen.findByRole("heading", {
        level: 2,
        name: "SP-1001 / RELEASE_STALE_LOCK_AND_REQUEUE",
      }),
    ).toBeInTheDocument();
  });

  it("toggles the diff to changed fields only and reveals raw snapshots", async () => {
    vi.spyOn(apiClient, "listAuditLogs").mockResolvedValue(AUDIT_LOGS);
    renderWithProviders(<AuditLog />);

    const diff = await screen.findByRole("table", {
      name: "Audit before and after diff",
    });
    expect(
      within(diff).getByRole("rowheader", {
        name: "orders[0].order_number",
      }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText("Changed fields only"));

    expect(
      screen.queryByRole("rowheader", {
        name: "orders[0].order_number",
      }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("rowheader", { name: "orders[0].status" }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByText("Before snapshot"));
    expect(screen.getByLabelText("Before snapshot JSON")).toHaveTextContent(
      "active_locks",
    );
  });

  it("shows a loading ledger before audit rows resolve", () => {
    vi.spyOn(apiClient, "listAuditLogs").mockReturnValue(
      pending<readonly PatchAuditLog[]>(),
    );

    renderWithProviders(<AuditLog />);

    const ledger = screen
      .getByRole("heading", { name: "Applied patches" })
      .closest("section");
    expect(ledger).toHaveAttribute("aria-busy", "true");
    expect(
      screen.queryByRole("table", { name: "Audit before and after diff" }),
    ).not.toBeInTheDocument();
  });

  it("renders a retryable ledger failure and recovers", async () => {
    vi.spyOn(apiClient, "listAuditLogs")
      .mockRejectedValueOnce(
        new ApiError({
          status: 503,
          code: "SERVICE_UNAVAILABLE",
          message: "Audit storage is unavailable.",
          details: {},
          correlationId: "req_test_audit_503",
        }),
      )
      .mockResolvedValue(AUDIT_LOGS);

    renderWithProviders(<AuditLog />);

    expect(
      await screen.findByText("Audit ledger unavailable"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(
      await screen.findByRole("button", { name: /SP-1001/ }),
    ).toBeInTheDocument();
  });

  it("renders an empty ledger without fabricating audit rows", async () => {
    vi.spyOn(apiClient, "listAuditLogs").mockResolvedValue([]);
    renderWithProviders(<AuditLog />);

    expect(
      await screen.findByText("No patches recorded yet"),
    ).toBeInTheDocument();
    expect(screen.getByText("0 patches / 0 incidents")).toBeInTheDocument();
  });
});
