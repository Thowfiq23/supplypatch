import { act, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { IncidentQueue } from "@/components/IncidentQueue";
import { INCIDENTS, TEST_NOW } from "@/test/fixtures";

function renderQueue(incidents = INCIDENTS) {
  return render(
    <MemoryRouter>
      <IncidentQueue incidents={incidents} />
    </MemoryRouter>,
  );
}

describe("IncidentQueue", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(TEST_NOW);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("orders active incidents by SLA urgency and keeps resolved rows last", () => {
    renderQueue();

    const queue = screen.getByRole("list", {
      name: "SLA-sorted incident queue",
    });
    const items = within(queue).getAllByRole("listitem");

    expect(items).toHaveLength(4);
    expect(items[0]).toHaveTextContent("SP-1005");
    expect(items[1]).toHaveTextContent("SP-1001");
    expect(items[2]).toHaveTextContent("SP-1003");
    expect(items[3]).toHaveTextContent("SP-1002");
    expect(items[3]).toHaveTextContent("Resolved");
  });

  it("links every incident to its triage route", () => {
    renderQueue();

    expect(
      screen.getByRole("link", { name: /Inventory allocation lock contention/i }),
    ).toHaveAttribute("href", "/incidents/incident-p1-lock");
    expect(
      screen.getByRole("link", { name: "Open triage for SP-1001" }),
    ).toHaveAttribute("href", "/incidents/incident-p1-lock");
    expect(
      screen.getByRole("link", { name: "Open triage for SP-1005" }),
    ).toHaveAttribute("href", "/incidents/incident-p2-breach");
  });

  it("ticks the live SLA countdown once per second", () => {
    renderQueue();

    const timer = screen.getByRole("timer", {
      name: "SLA 30:00 remaining for SP-1001",
    });
    expect(timer).toHaveTextContent("30:00");

    act(() => {
      vi.advanceTimersByTime(1_000);
    });

    expect(
      screen.getByRole("timer", {
        name: "SLA 29:59 remaining for SP-1001",
      }),
    ).toHaveTextContent("29:59");
  });

  it("flags breached SLAs and stops the clock on resolved incidents", () => {
    renderQueue();

    expect(
      screen.getByRole("timer", {
        name: "SLA breached by 05:00 for SP-1005",
      }),
    ).toHaveTextContent("+05:00");
    expect(
      screen.getByRole("timer", {
        name: "SLA timer stopped for SP-1002",
      }),
    ).toHaveTextContent("Stopped");
  });

  it("renders an actionable empty state", () => {
    renderQueue([]);

    expect(screen.getByText("No incidents in the queue")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: /Open Chaos Lab/i }),
    ).toHaveAttribute("href", "/chaos");
  });
});
