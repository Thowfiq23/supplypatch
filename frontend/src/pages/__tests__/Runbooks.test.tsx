import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ApiError, apiClient } from "@/api/client";
import { Runbooks } from "@/pages/Runbooks";
import {
  RUNBOOK_SEARCH_RESULTS,
  RUNBOOKS,
} from "@/test/fixtures";
import { renderWithProviders } from "@/test/render";
import type { Runbook } from "@/types/api";

function pending<T>(): Promise<T> {
  return new Promise<T>(() => undefined);
}

function getSection(name: string): HTMLElement {
  const heading = screen.getByRole("heading", { name });
  const section = heading.closest("section");
  if (section === null) {
    throw new Error(`Expected a section for ${name}.`);
  }
  return section;
}

describe("Runbooks", () => {
  it("renders the SOP catalog and the selected runbook markdown", async () => {
    vi.spyOn(apiClient, "listRunbooks").mockResolvedValue(RUNBOOKS);

    renderWithProviders(<Runbooks />);

    expect(
      await screen.findByRole("heading", {
        level: 1,
        name: "Runbooks, grounded in evidence.",
      }),
    ).toBeInTheDocument();
    expect(await screen.findByText("3 SOPs / 3 categories")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /SOP-EDI-003/ }),
    ).toHaveAttribute("aria-current", "true");
    expect(
      screen.getByLabelText("SOP-EDI-003 markdown"),
    ).toHaveTextContent("Malformed Partner EDI Payload and DLQ Replay");
    expect(
      screen.getByRole("heading", {
        level: 2,
        name: "Malformed Partner EDI Payload and DLQ Replay",
      }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /SOP-DB-LOCK-001/ }));

    expect(
      screen.getByLabelText("SOP-DB-LOCK-001 markdown"),
    ).toHaveTextContent("Release the lock and requeue every affected order");
    expect(screen.getAllByText("Database").length).toBeGreaterThan(0);
  });

  it("runs hybrid search with an error-code filter and opens a ranked result", async () => {
    vi.spyOn(apiClient, "listRunbooks").mockResolvedValue(RUNBOOKS);
    const search = vi
      .spyOn(apiClient, "searchRunbooks")
      .mockResolvedValue(RUNBOOK_SEARCH_RESULTS);

    renderWithProviders(<Runbooks />);

    fireEvent.change(await screen.findByLabelText("Search SOPs"), {
      target: { value: "malformed EDI quantity" },
    });
    fireEvent.change(screen.getByLabelText("Error code (optional)"), {
      target: { value: "EDI_SCHEMA_VALIDATION_FAILED" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));

    expect(await screen.findByText("94% match")).toBeInTheDocument();
    await waitFor(() => {
      expect(search).toHaveBeenCalledWith({
        query: "malformed EDI quantity",
        errorCode: "EDI_SCHEMA_VALIDATION_FAILED",
        limit: 10,
      });
    });
    const searchSection = getSection("Hybrid SOP search");
    expect(
      within(searchSection).getByRole("button", { name: /SOP-EDI-003/ }),
    ).toHaveAttribute("aria-current", "true");
    expect(screen.getByText("94% hybrid match")).toBeInTheDocument();

    fireEvent.click(
      within(searchSection).getByRole("button", { name: /SOP-INV-002/ }),
    );

    expect(
      screen.getByRole("heading", {
        level: 2,
        name: "Reconcile Allocated Inventory Drift",
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("71% hybrid match")).toBeInTheDocument();
  });

  it("clears a completed search back to the full library", async () => {
    vi.spyOn(apiClient, "listRunbooks").mockResolvedValue(RUNBOOKS);
    vi.spyOn(apiClient, "searchRunbooks").mockResolvedValue(
      RUNBOOK_SEARCH_RESULTS,
    );

    renderWithProviders(<Runbooks />);

    fireEvent.change(await screen.findByLabelText("Search SOPs"), {
      target: { value: "ATP drift" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByText("94% match")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Clear" }));

    expect(
      screen.queryByText("94% match"),
    ).not.toBeInTheDocument();
    expect(screen.getByLabelText("Search SOPs")).toHaveValue("");
  });

  it("reports an empty hybrid search without dropping the catalog", async () => {
    vi.spyOn(apiClient, "listRunbooks").mockResolvedValue(RUNBOOKS);
    vi.spyOn(apiClient, "searchRunbooks").mockResolvedValue([]);

    renderWithProviders(<Runbooks />);

    fireEvent.change(await screen.findByLabelText("Search SOPs"), {
      target: { value: "nothing matches this" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));

    expect(
      await screen.findByText(/No SOP matched this query/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /SOP-EDI-003/ }),
    ).toBeInTheDocument();
  });

  it("shows a loading library scaffold before runbooks resolve", () => {
    vi.spyOn(apiClient, "listRunbooks").mockReturnValue(
      pending<readonly Runbook[]>(),
    );

    renderWithProviders(<Runbooks />);

    expect(screen.getByText("Loading SOP library")).toBeInTheDocument();
    expect(screen.queryByLabelText(/markdown/)).not.toBeInTheDocument();
  });

  it("renders a retryable library failure and recovers", async () => {
    vi.spyOn(apiClient, "listRunbooks")
      .mockRejectedValueOnce(
        new ApiError({
          status: 503,
          code: "SERVICE_UNAVAILABLE",
          message: "Runbook search is unavailable.",
          details: {},
          correlationId: "req_test_runbooks_503",
        }),
      )
      .mockResolvedValue(RUNBOOKS);

    renderWithProviders(<Runbooks />);

    expect(
      await screen.findByText("SOP library unavailable"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(
      await screen.findByLabelText("SOP-EDI-003 markdown"),
    ).toBeInTheDocument();
  });

  it("surfaces a hybrid search failure with a retry control", async () => {
    vi.spyOn(apiClient, "listRunbooks").mockResolvedValue(RUNBOOKS);
    vi.spyOn(apiClient, "searchRunbooks").mockRejectedValue(
      new ApiError({
        status: 500,
        code: "SEARCH_FAILED",
        message: "Embedding index is offline.",
        details: {},
        correlationId: "req_test_search_500",
      }),
    );

    renderWithProviders(<Runbooks />);

    fireEvent.change(await screen.findByLabelText("Search SOPs"), {
      target: { value: "lock contention" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));

    expect(await screen.findByText("Hybrid search failed")).toBeInTheDocument();
    expect(screen.getByText("Embedding index is offline.")).toBeInTheDocument();
  });
});
