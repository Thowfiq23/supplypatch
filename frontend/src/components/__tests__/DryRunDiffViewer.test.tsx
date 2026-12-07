import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  buildDryRunDiff,
  DryRunDiffViewer,
} from "@/components/DryRunDiffViewer";
import {
  createDryRunResponse,
  PATCH_APPLY_RESPONSE,
  TEST_NOW,
} from "@/test/fixtures";
import type { IncidentStatus } from "@/types/api";

interface ViewerOptions {
  readonly dryRunBlocker?: string | null;
  readonly incidentStatus?: IncidentStatus;
}

function renderViewer(options: ViewerOptions = {}) {
  const onRequestDryRun = vi.fn();
  const onApply = vi.fn();

  render(
    <DryRunDiffViewer
      dryRun={null}
      dryRunBlocker={options.dryRunBlocker ?? null}
      isDryRunning={false}
      onRequestDryRun={onRequestDryRun}
      onApply={onApply}
      isApplying={false}
      applyResult={null}
      incidentStatus={options.incidentStatus ?? "PATCH_READY"}
    />,
  );

  return { onRequestDryRun, onApply };
}

describe("buildDryRunDiff", () => {
  it("flattens nested JSON snapshots into stable before/after paths", () => {
    const rows = buildDryRunDiff(
      {
        status: "ALLOCATING",
        nested: { count: 1, label: "unchanged" },
        items: [{ qty: 3 }],
      },
      {
        status: "ALLOCATED",
        nested: { count: 1, label: "unchanged" },
        items: [{ qty: 4 }],
      },
    );

    const byPath = new Map(rows.map((row) => [row.path, row]));

    expect(byPath.get("status")).toEqual({
      path: "status",
      before: "ALLOCATING",
      after: "ALLOCATED",
      changed: true,
    });
    expect(byPath.get("nested.count")?.changed).toBe(false);
    expect(byPath.get("nested.label")?.changed).toBe(false);
    expect(byPath.get("items[0].qty")).toEqual({
      path: "items[0].qty",
      before: "3",
      after: "4",
      changed: true,
    });
  });

  it("marks missing leaves against an em dash placeholder", () => {
    const rows = buildDryRunDiff({ keep: true }, { keep: true, added: "x" });

    expect(rows.find((row) => row.path === "added")).toEqual({
      path: "added",
      before: "—",
      after: "x",
      changed: true,
    });
  });
});

describe("DryRunDiffViewer", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(TEST_NOW);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("keeps Apply disabled until a dry-run returns an approval token", () => {
    const { onRequestDryRun } = renderViewer();

    expect(screen.getByText("No rolled-back preview yet")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Approve & Apply Patch" }),
    ).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "Run dry-run" }));
    expect(onRequestDryRun).toHaveBeenCalledTimes(1);
  });

  it("disables the dry-run request when a blocker is present", () => {
    renderViewer({
      dryRunBlocker: "Run triage before requesting a dry-run.",
    });

    expect(
      screen.getByText("Run triage before requesting a dry-run."),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run dry-run" })).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Approve & Apply Patch" }),
    ).toBeDisabled();
  });

  it("renders the side-by-side diff and forwards the operator note", () => {
    const dryRun = createDryRunResponse();
    const onRequestDryRun = vi.fn();
    const onApply = vi.fn();

    render(
      <DryRunDiffViewer
        dryRun={dryRun}
        dryRunBlocker={null}
        isDryRunning={false}
        onRequestDryRun={onRequestDryRun}
        onApply={onApply}
        isApplying={false}
        applyResult={null}
        incidentStatus="PATCH_READY"
      />,
    );

    expect(screen.getByText("Dry-run preview")).toBeInTheDocument();
    expect(
      screen.getByRole("table", { name: "Dry-run before and after diff" }),
    ).toBeInTheDocument();
    expect(screen.getByText("orders[0].status")).toBeInTheDocument();
    expect(screen.getAllByText("ALLOCATING")).toHaveLength(2);
    expect(screen.getAllByText("ALLOCATED")).toHaveLength(2);

    const applyButton = screen.getByRole("button", {
      name: "Approve & Apply Patch",
    });
    expect(applyButton).toBeEnabled();

    fireEvent.change(screen.getByLabelText("Operator note (optional)"), {
      target: { value: "Verified lock holder and requeue scope." },
    });
    fireEvent.click(applyButton);

    expect(onApply).toHaveBeenCalledWith(
      "Verified lock holder and requeue scope.",
    );
  });

  it("blocks apply after the approval token expires", () => {
    const dryRun = createDryRunResponse({
      expires_at: new Date(TEST_NOW.getTime() - 1_000).toISOString(),
    });

    render(
      <DryRunDiffViewer
        dryRun={dryRun}
        dryRunBlocker={null}
        isDryRunning={false}
        onRequestDryRun={vi.fn()}
        onApply={vi.fn()}
        isApplying={false}
        applyResult={null}
        incidentStatus="PATCH_READY"
      />,
    );

    expect(screen.getByText("Approval expired")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Approve & Apply Patch" }),
    ).toBeDisabled();
    expect(
      screen.getByText(
        "The approval token expired. Run a fresh dry-run to mint a new token.",
      ),
    ).toBeInTheDocument();
  });

  it("renders the audit confirmation after a patch is applied", () => {
    render(
      <DryRunDiffViewer
        dryRun={createDryRunResponse()}
        dryRunBlocker={null}
        isDryRunning={false}
        onRequestDryRun={vi.fn()}
        onApply={vi.fn()}
        isApplying={false}
        applyResult={PATCH_APPLY_RESPONSE}
        incidentStatus="RESOLVED"
      />,
    );

    expect(screen.getByText("Patch applied")).toBeInTheDocument();
    expect(screen.getByText(/audit-patch-1001/i)).toBeInTheDocument();
  });
});
