import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { InventoryTable } from "@/components/InventoryTable";
import { INVENTORY } from "@/test/fixtures";

function getRow(skuCode: string): HTMLElement {
  const row = screen.getByText(skuCode).closest("tr");
  if (row === null) {
    throw new Error(`Expected a table row for ${skuCode}.`);
  }
  return row;
}

describe("InventoryTable", () => {
  it("renders warehouse ATP positions and highlights exceptions", () => {
    render(<InventoryTable rows={INVENTORY} />);

    expect(getRow("SKU-1001")).toHaveAttribute("data-state", "negative");
    expect(getRow("SKU-1002")).toHaveAttribute("data-state", "low");
    expect(getRow("SKU-1003")).toHaveAttribute("data-state", "healthy");

    expect(screen.getByText("Negative ATP")).toBeInTheDocument();
    expect(screen.getByText("Low stock")).toBeInTheDocument();
    expect(screen.getAllByText("Healthy")).toHaveLength(1);
    expect(screen.getByText("-4")).toBeInTheDocument();
  });

  it("filters to low-stock and negative positions", () => {
    render(<InventoryTable rows={INVENTORY} />);

    fireEvent.click(screen.getByRole("checkbox", { name: "Low stock only" }));

    expect(screen.getByText("SKU-1001")).toBeInTheDocument();
    expect(screen.getByText("SKU-1002")).toBeInTheDocument();
    expect(screen.queryByText("SKU-1003")).not.toBeInTheDocument();
  });

  it("filters by warehouse or SKU text and clears the filter", () => {
    render(<InventoryTable rows={INVENTORY} />);

    const search = screen.getByRole("searchbox", {
      name: "Filter inventory by warehouse or SKU",
    });
    fireEvent.change(search, { target: { value: "mumbai" } });

    expect(screen.getByText("SKU-1003")).toBeInTheDocument();
    expect(screen.queryByText("SKU-1001")).not.toBeInTheDocument();

    fireEvent.change(search, { target: { value: "missing" } });
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));

    expect(screen.getByText("SKU-1001")).toBeInTheDocument();
    expect(screen.getByText("SKU-1003")).toBeInTheDocument();
  });
});
