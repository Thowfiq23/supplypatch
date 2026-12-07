import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it } from "vitest";

import { Layout } from "@/components/Layout";

function renderLayout(initialPath: string) {
  return render(
    <MemoryRouter initialEntries={[initialPath]}>
      <Routes>
        <Route element={<Layout />}>
          <Route index element={<p>Control tower outlet</p>} />
          <Route path="chaos" element={<p>Chaos lab outlet</p>} />
          <Route path="incidents/:id" element={<p>Triage outlet</p>} />
          <Route path="dlq" element={<p>DLQ outlet</p>} />
          <Route path="runbooks" element={<p>Runbooks outlet</p>} />
          <Route path="audit" element={<p>Audit outlet</p>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

describe("Layout", () => {
  it("renders all primary destinations and the skip link", () => {
    renderLayout("/");

    const navigation = screen.getByRole("navigation", { name: "Primary" });
    expect(navigation).toBeInTheDocument();

    for (const label of [
      "Control Tower",
      "Chaos Lab",
      "DLQ Inspector",
      "Runbooks",
      "Patch Audit",
    ]) {
      expect(
        screen.getByRole("link", { name: new RegExp(label, "i") }),
      ).toBeInTheDocument();
    }

    const skipLink = screen.getByRole("link", { name: "Skip to content" });
    expect(skipLink).toHaveAttribute("href", "#main-content");
    expect(screen.getByRole("main")).toHaveAttribute("id", "main-content");
  });

  it("marks the active route and updates it after navigation", () => {
    renderLayout("/");

    const controlTower = screen.getByRole("link", {
      name: /Control Tower/i,
    });
    expect(controlTower).toHaveAttribute("aria-current", "page");

    fireEvent.click(screen.getByRole("link", { name: /Chaos Lab/i }));

    expect(
      screen.getByRole("link", { name: /Chaos Lab/i }),
    ).toHaveAttribute("aria-current", "page");
    expect(controlTower).not.toHaveAttribute("aria-current");
    expect(screen.getByText("Chaos lab outlet")).toBeInTheDocument();
  });

  it("links to the active incident from the triage navigation slot", () => {
    renderLayout("/incidents/INC-01");

    const triageLink = screen.getByRole("link", {
      name: /Triage Console/i,
    });
    expect(triageLink).toHaveAttribute("href", "/incidents/INC-01");
    expect(triageLink).toHaveAttribute("aria-current", "page");
    expect(
      within(screen.getByRole("banner")).getByText("INC-01"),
    ).toBeInTheDocument();
  });

  it("renders a non-interactive triage hint when no incident is selected", () => {
    renderLayout("/");

    expect(
      screen.queryByRole("link", { name: /Triage Console/i }),
    ).not.toBeInTheDocument();
    expect(screen.getByText("Select an incident")).toBeInTheDocument();
  });
});
