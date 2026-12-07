import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ApiError, apiClient } from "@/api/client";
import { DlqInspector } from "@/pages/DlqInspector";
import {
  DLQ_ENTRIES,
  REPLAYED_DLQ_ENTRY,
} from "@/test/fixtures";
import { renderWithProviders } from "@/test/render";
import type { DlqEntry, JsonObject } from "@/types/api";

const VALID_PAYLOAD: JsonObject = {
  order_number: "ORD-2026-2001",
  external_order_ref: "ERP-EXT-9001",
  customer_name: "Nisha Rao",
  ship_to_city: "Chennai",
  items: [{ sku_code: "SKU-1001", quantity: 5 }],
};

function pending<T>(): Promise<T> {
  return new Promise<T>(() => undefined);
}

describe("DlqInspector", () => {
  it("renders the queue, validation issues, and the JSON patch editor", async () => {
    vi.spyOn(apiClient, "listDlqEntries").mockResolvedValue(DLQ_ENTRIES);

    renderWithProviders(<DlqInspector />);

    expect(
      await screen.findByRole("heading", {
        level: 1,
        name: "Dead-letter queue inspector.",
      }),
    ).toBeInTheDocument();
    expect(await screen.findByText("3 failed / 1 replayed")).toBeInTheDocument();

    const queue = screen.getByRole("button", {
      name: /dlq-inc03-qty-string/,
    });
    expect(queue).toHaveAttribute("aria-current", "true");
    expect(screen.getByText("items[0].quantity")).toBeInTheDocument();
    expect(
      screen.getByText("Input should be a valid integer"),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Patched payload JSON")).toHaveValue(
      JSON.stringify(DLQ_ENTRIES[0]?.raw_payload ?? {}, null, 2),
    );
    expect(
      screen.getByRole("button", { name: "Replay payload" }),
    ).toBeEnabled();
  });

  it("replays an edited payload and reflects the committed DLQ row", async () => {
    vi.spyOn(apiClient, "listDlqEntries").mockResolvedValue(DLQ_ENTRIES);
    const replay = vi
      .spyOn(apiClient, "replayDlqEntry")
      .mockResolvedValue(REPLAYED_DLQ_ENTRY);

    renderWithProviders(<DlqInspector />);

    const editor = await screen.findByLabelText("Patched payload JSON");
    fireEvent.change(editor, {
      target: { value: JSON.stringify(VALID_PAYLOAD, null, 2) },
    });
    fireEvent.click(screen.getByRole("button", { name: "Replay payload" }));

    expect(await screen.findByText("Payload replayed")).toBeInTheDocument();
    await waitFor(() => {
      expect(replay).toHaveBeenCalledWith("dlq-qty-string", {
        patched_payload: VALID_PAYLOAD,
      });
    });
    expect(screen.getAllByText("order-replayed-2001").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Replayed").length).toBeGreaterThan(0);
    expect(
      screen.getByText(/Replay is disabled; the original payload/),
    ).toBeInTheDocument();
  });

  it("blocks replay on invalid JSON and restores it after formatting", async () => {
    vi.spyOn(apiClient, "listDlqEntries").mockResolvedValue(DLQ_ENTRIES);
    renderWithProviders(<DlqInspector />);

    const editor = await screen.findByLabelText("Patched payload JSON");
    fireEvent.change(editor, { target: { value: "{not-json" } });

    expect(
      screen.getByText(/JSON parse error:/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Replay payload" }),
    ).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Format JSON" }),
    ).toBeDisabled();

    fireEvent.change(editor, {
      target: { value: JSON.stringify(VALID_PAYLOAD) },
    });
    fireEvent.click(screen.getByRole("button", { name: "Format JSON" }));
    expect(editor).toHaveValue(JSON.stringify(VALID_PAYLOAD, null, 2));
    expect(
      screen.getByRole("button", { name: "Replay payload" }),
    ).toBeEnabled();
  });

  it("surfaces a 409 replay conflict without losing the editor draft", async () => {
    vi.spyOn(apiClient, "listDlqEntries").mockResolvedValue(DLQ_ENTRIES);
    vi.spyOn(apiClient, "replayDlqEntry").mockRejectedValue(
      new ApiError({
        status: 409,
        code: "CONFLICT",
        message: "An order already exists for this external reference.",
        details: { external_order_ref: "ERP-EXT-9001" },
        correlationId: "req_test_409",
      }),
    );

    renderWithProviders(<DlqInspector />);

    const editor = await screen.findByLabelText("Patched payload JSON");
    fireEvent.change(editor, {
      target: { value: JSON.stringify(VALID_PAYLOAD, null, 2) },
    });
    fireEvent.click(screen.getByRole("button", { name: "Replay payload" }));

    expect(await screen.findByText("Replay rejected")).toBeInTheDocument();
    expect(
      screen.getByText("An order already exists for this external reference."),
    ).toBeInTheDocument();
    expect(editor).toHaveValue(JSON.stringify(VALID_PAYLOAD, null, 2));
  });

  it("filters to replayed entries and disables their replay control", async () => {
    vi.spyOn(apiClient, "listDlqEntries").mockResolvedValue(DLQ_ENTRIES);
    renderWithProviders(<DlqInspector />);

    fireEvent.click(
      await screen.findByRole("button", { name: "Replayed" }),
    );

    const queue = screen.getByRole("group", {
      name: "Filter DLQ entries by status",
    });
    expect(within(queue).getByRole("button", { name: "Replayed" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(
      screen.getByText(/Idempotency dlq-inc03-replayed/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Replay payload" }),
    ).toBeDisabled();
  });

  it("shows a loading queue before entries resolve", () => {
    vi.spyOn(apiClient, "listDlqEntries").mockReturnValue(
      pending<readonly DlqEntry[]>(),
    );

    renderWithProviders(<DlqInspector />);

    const queueHeading = screen.getByRole("heading", {
      name: "Partner payloads",
    });
    const queueSection = queueHeading.closest("section");
    expect(queueSection).toHaveAttribute("aria-busy", "true");
    expect(
      screen.queryByRole("button", { name: "Replay payload" }),
    ).not.toBeInTheDocument();
  });

  it("renders a retryable queue failure and recovers", async () => {
    vi.spyOn(apiClient, "listDlqEntries")
      .mockRejectedValueOnce(
        new ApiError({
          status: 503,
          code: "SERVICE_UNAVAILABLE",
          message: "DLQ storage is unavailable.",
          details: {},
          correlationId: "req_test_503",
        }),
      )
      .mockResolvedValue(DLQ_ENTRIES);

    renderWithProviders(<DlqInspector />);

    expect(
      await screen.findByText("DLQ queue unavailable"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));

    expect(
      await screen.findByRole("button", { name: /dlq-inc03-qty-string/ }),
    ).toBeInTheDocument();
  });
});
