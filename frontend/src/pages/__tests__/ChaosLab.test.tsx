import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ApiError, apiClient } from "@/api/client";
import { ChaosLab } from "@/pages/ChaosLab";
import {
  CHAOS_RESET_RESPONSE,
  CHAOS_TRIGGER_RESPONSE,
} from "@/test/fixtures";
import { renderWithProviders } from "@/test/render";
import type { ChaosTriggerResponse } from "@/types/api";

function deferred<T>(): {
  readonly promise: Promise<T>;
  readonly resolve: (value: T) => void;
} {
  let resolveValue: ((value: T) => void) | undefined;
  const promise = new Promise<T>((resolve) => {
    resolveValue = resolve;
  });

  return {
    promise,
    resolve: (value) => {
      resolveValue?.(value);
    },
  };
}

function getScenarioCard(title: string): HTMLElement {
  const card = screen.getByRole("heading", { name: title }).closest("article");
  if (card === null) {
    throw new Error(`Expected a scenario card for ${title}.`);
  }
  return card;
}

describe("ChaosLab", () => {
  it("renders all five scenario cards and the reset control", () => {
    renderWithProviders(<ChaosLab />);

    for (const title of [
      "Inventory allocation lock contention",
      "Orphaned allocation & negative ATP drift",
      "Malformed partner EDI payloads",
      "Slow batch query & statement timeout",
      "Primary warehouse stockout & SLA risk",
    ]) {
      expect(screen.getByRole("heading", { name: title })).toBeInTheDocument();
    }

    expect(
      screen.getAllByRole("button", { name: "Trigger fault" }),
    ).toHaveLength(5);
    expect(
      screen.getByRole("button", { name: "Reset sandbox" }),
    ).toBeInTheDocument();
    expect(screen.getByText("INC-01")).toBeInTheDocument();
    expect(screen.getByText("INC-05")).toBeInTheDocument();
  });

  it("triggers a scenario and links the injected incident to triage", async () => {
    const trigger = vi
      .spyOn(apiClient, "triggerChaos")
      .mockResolvedValue(CHAOS_TRIGGER_RESPONSE);
    renderWithProviders(<ChaosLab />);

    const card = getScenarioCard("Inventory allocation lock contention");
    fireEvent.click(within(card).getByRole("button", { name: "Trigger fault" }));

    await waitFor(() => {
      expect(trigger).toHaveBeenCalledWith("INC-01");
    });
    expect(
      await screen.findByRole("link", { name: /Open triage console/i }),
    ).toHaveAttribute("href", "/incidents/incident-p1-lock");
    expect(
      within(
        getScenarioCard("Inventory allocation lock contention"),
      ).getByRole("button", { name: "Re-inject fault" }),
    ).toBeInTheDocument();
    expect(
      screen.getAllByText(/Injected · SP-1001/).length,
    ).toBeGreaterThan(0);
  });

  it("locks every control while an injection is in flight", async () => {
    const gate = deferred<ChaosTriggerResponse>();
    vi.spyOn(apiClient, "triggerChaos").mockReturnValue(gate.promise);
    renderWithProviders(<ChaosLab />);

    const card = getScenarioCard("Inventory allocation lock contention");
    fireEvent.click(within(card).getByRole("button", { name: "Trigger fault" }));

    expect(
      await screen.findByRole("button", { name: "Injecting fault" }),
    ).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reset sandbox" })).toBeDisabled();
    expect(
      within(
        getScenarioCard("Malformed partner EDI payloads"),
      ).getByRole("button", { name: "Trigger fault" }),
    ).toBeDisabled();

    await act(async () => {
      gate.resolve(CHAOS_TRIGGER_RESPONSE);
      await gate.promise;
    });

    expect(
      within(card).getByRole("button", { name: "Re-inject fault" }),
    ).toBeEnabled();
  });

  it("surfaces a correlation-tagged injection failure and the kill-switch hint", async () => {
    vi.spyOn(apiClient, "triggerChaos").mockRejectedValue(
      new ApiError({
        status: 404,
        code: "NOT_FOUND",
        message: "Chaos scenario routes are not mounted.",
        details: {},
        correlationId: "req_chaos_404",
      }),
    );
    renderWithProviders(<ChaosLab />);

    fireEvent.click(
      within(
        getScenarioCard("Inventory allocation lock contention"),
      ).getByRole("button", { name: "Trigger fault" }),
    );

    expect(
      await screen.findByText("Injection failed for INC-01"),
    ).toBeInTheDocument();
    expect(screen.getByText("NOT_FOUND / HTTP 404")).toBeInTheDocument();
    expect(screen.getByText("correlation req_chaos_404")).toBeInTheDocument();
    expect(
      screen.getByText(/ENABLE_CHAOS_LAB=true and restart the API/i),
    ).toBeInTheDocument();
    expect(
      screen.getAllByRole("button", { name: "Trigger fault" })[0],
    ).toBeEnabled();
  });

  it("requires confirmation before resetting the sandbox", async () => {
    const reset = vi
      .spyOn(apiClient, "resetChaos")
      .mockResolvedValue(CHAOS_RESET_RESPONSE);
    renderWithProviders(<ChaosLab />);

    fireEvent.click(screen.getByRole("button", { name: "Reset sandbox" }));

    expect(
      screen.getByText("Confirm reset of sandbox state?"),
    ).toBeInTheDocument();
    expect(reset).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Confirm reset" }));

    const summary = await screen.findByRole("status", {
      name: "Sandbox reset complete",
    });
    expect(reset).toHaveBeenCalledTimes(1);

    const orderStat = within(summary).getByText("Orders removed").parentElement;
    if (orderStat === null) {
      throw new Error("Expected the reset summary stat wrapper.");
    }
    expect(orderStat).toHaveTextContent("4");
    expect(summary).toHaveTextContent("Inventory rows");
    expect(summary).toHaveTextContent("12");
  });

  it("cancels the reset confirmation without calling the API", () => {
    const reset = vi.spyOn(apiClient, "resetChaos");
    renderWithProviders(<ChaosLab />);

    fireEvent.click(screen.getByRole("button", { name: "Reset sandbox" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(
      screen.queryByText("Confirm reset of sandbox state?"),
    ).not.toBeInTheDocument();
    expect(reset).not.toHaveBeenCalled();
  });
});
