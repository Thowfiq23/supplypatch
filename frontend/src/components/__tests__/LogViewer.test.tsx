import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { LogViewer } from "@/components/LogViewer";
import { INCIDENT_LOGS } from "@/test/fixtures";

function getTimeline(): HTMLElement {
  return screen.getByRole("list", { name: "Correlated log timeline" });
}

describe("LogViewer", () => {
  it("renders correlated logs newest first with expandable JSON context", () => {
    render(<LogViewer logs={INCIDENT_LOGS} />);

    const items = within(getTimeline()).getAllByRole("listitem");
    expect(items).toHaveLength(4);
    expect(items[0]).toHaveTextContent("allocation.lock_wait");
    expect(items[3]).toHaveTextContent("worker.lock_probe");
    expect(screen.getByText("4 correlated events")).toBeInTheDocument();

    expect(screen.getAllByText("JSON context")).toHaveLength(4);
    expect(screen.getAllByText(/"lock_pid": 4812/).length).toBe(2);
  });

  it("filters by level and free-text search", () => {
    render(<LogViewer logs={INCIDENT_LOGS} />);

    fireEvent.change(screen.getByRole("combobox", { name: "Level" }), {
      target: { value: "ERROR" },
    });

    expect(within(getTimeline()).getAllByRole("listitem")).toHaveLength(1);
    expect(getTimeline()).toHaveTextContent("allocation.lock_wait");
    expect(getTimeline()).not.toHaveTextContent("inventory.atp_drift");
    expect(screen.getByText("1 shown")).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText("Search events, messages, JSON"), {
      target: { value: "atp_drift" },
    });

    expect(screen.getByText("No logs match this filter")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Clear log filters" }));

    expect(within(getTimeline()).getAllByRole("listitem")).toHaveLength(4);
    expect(screen.getByRole("combobox", { name: "Level" })).toHaveValue("ALL");
  });

  it("searches log context JSON as well as message text", () => {
    render(<LogViewer logs={INCIDENT_LOGS} />);

    fireEvent.change(
      screen.getByPlaceholderText("Search events, messages, JSON"),
      { target: { value: "4812" } },
    );

    const items = within(getTimeline()).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent("allocation.lock_wait");
    expect(items[1]).toHaveTextContent("worker.lock_probe");
  });

  it("renders an actionable empty state when no logs exist", () => {
    render(<LogViewer logs={[]} />);

    expect(screen.getByText("No correlated logs yet")).toBeInTheDocument();
    expect(
      screen.queryByRole("list", { name: "Correlated log timeline" }),
    ).not.toBeInTheDocument();
  });
});
