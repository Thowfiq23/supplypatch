import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ApiError, apiClient } from "@/api/client";
import { RcaDrawer } from "@/components/RcaDrawer";
import { RCA_MARKDOWN } from "@/test/fixtures";
import { renderWithProviders } from "@/test/render";

function renderDrawer(open = true, onClose = vi.fn()) {
  return {
    onClose,
    ...renderWithProviders(
      <RcaDrawer
        open={open}
        incidentId="incident-p1-lock"
        incidentKey="SP-1001"
        onClose={onClose}
      />,
      "/incidents/incident-p1-lock",
    ),
  };
}

describe("RcaDrawer", () => {
  it("does not fetch or render when closed", () => {
    const rca = vi.spyOn(apiClient, "getIncidentRca");
    const { onClose } = renderDrawer(false);

    expect(onClose).not.toHaveBeenCalled();
    expect(rca).not.toHaveBeenCalled();
    expect(
      screen.queryByRole("dialog", { name: "RCA Markdown" }),
    ).not.toBeInTheDocument();
  });

  it("loads the Markdown report and copies it to the clipboard", async () => {
    const rca = vi
      .spyOn(apiClient, "getIncidentRca")
      .mockResolvedValue(RCA_MARKDOWN);
    const writeText = vi.fn(() => Promise.resolve());
    Object.defineProperty(window.navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });

    renderDrawer();

    expect(
      screen.getByRole("dialog", { name: "RCA Markdown" }),
    ).toBeInTheDocument();
    expect(await screen.findByLabelText("RCA Markdown report")).toHaveTextContent(
      "Post-Incident RCA",
    );
    expect(rca).toHaveBeenCalledWith("incident-p1-lock");

    fireEvent.click(screen.getByRole("button", { name: "Copy Markdown" }));

    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith(RCA_MARKDOWN);
    });
    expect(
      await screen.findByRole("button", { name: "Copied" }),
    ).toBeInTheDocument();
  });

  it("downloads the report as a Markdown file", async () => {
    vi.spyOn(apiClient, "getIncidentRca").mockResolvedValue(RCA_MARKDOWN);
    const createObjectUrl = vi.fn(() => "blob:rca-markdown");
    const revokeObjectUrl = vi.fn();
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      value: createObjectUrl,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      value: revokeObjectUrl,
    });
    const anchorClick = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => undefined);

    renderDrawer();

    await screen.findByLabelText("RCA Markdown report");
    fireEvent.click(
      screen.getByRole("button", { name: "Download Markdown" }),
    );

    expect(createObjectUrl).toHaveBeenCalledWith(expect.any(Blob));
    expect(anchorClick).toHaveBeenCalledTimes(1);
    await waitFor(() => {
      expect(revokeObjectUrl).toHaveBeenCalledWith("blob:rca-markdown");
    });
  });

  it("closes from the close control and the Escape key", async () => {
    vi.spyOn(apiClient, "getIncidentRca").mockResolvedValue(RCA_MARKDOWN);
    const { onClose } = renderDrawer();

    await screen.findByLabelText("RCA Markdown report");

    fireEvent.click(screen.getByRole("button", { name: "Close RCA drawer" }));
    fireEvent.keyDown(document, { key: "Escape" });

    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("surfaces a correlation-tagged export failure", async () => {
    vi.spyOn(apiClient, "getIncidentRca").mockRejectedValue(
      new ApiError({
        status: 409,
        code: "RCA_NOT_READY",
        message: "Run triage before exporting an RCA report.",
        details: {},
        correlationId: "req_rca_409",
      }),
    );

    renderDrawer();

    expect(
      await screen.findByText("RCA export unavailable"),
    ).toBeInTheDocument();
    expect(screen.getByText("RCA_NOT_READY / HTTP 409")).toBeInTheDocument();
    expect(screen.getByText("correlation req_rca_409")).toBeInTheDocument();
  });
});
