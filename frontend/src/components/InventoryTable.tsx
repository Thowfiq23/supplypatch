import { AlertOctagon, Search, ShieldCheck, TriangleAlert } from "lucide-react";
import { useMemo, useState, type ReactElement } from "react";

import { cn } from "@/lib/cn";
import { formatQuantity } from "@/lib/format";
import type { Inventory } from "@/types/api";

type InventoryState = "negative" | "low" | "healthy";

const STATE_LABELS: Record<InventoryState, string> = {
  negative: "Negative ATP",
  low: "Low stock",
  healthy: "Healthy",
};

const STATE_STYLES: Record<InventoryState, string> = {
  negative: "border-danger/30 bg-danger/[0.08] text-danger",
  low: "border-signal/30 bg-signal/[0.08] text-signal",
  healthy: "border-mint/20 bg-mint/[0.05] text-mint",
};

function inventoryState(row: Inventory): InventoryState {
  if (row.available_to_promise < 0) {
    return "negative";
  }
  if (row.is_low_stock || row.available_to_promise < row.reorder_point) {
    return "low";
  }
  return "healthy";
}

function StatusBadge({
  state,
}: {
  readonly state: InventoryState;
}): ReactElement {
  const Icon =
    state === "negative"
      ? AlertOctagon
      : state === "low"
        ? TriangleAlert
        : ShieldCheck;

  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono text-[9px] uppercase tracking-[0.12em]",
        STATE_STYLES[state],
      )}
    >
      <Icon aria-hidden="true" className="size-3" />
      {STATE_LABELS[state]}
    </span>
  );
}

function InventoryRow({ row }: { readonly row: Inventory }): ReactElement {
  const state = inventoryState(row);
  const rowClass =
    state === "negative"
      ? "bg-danger/[0.06] hover:bg-danger/[0.09]"
      : state === "low"
        ? "bg-signal/[0.04] hover:bg-signal/[0.07]"
        : "hover:bg-ink-850/50";
  const markerClass =
    state === "negative"
      ? "bg-danger"
      : state === "low"
        ? "bg-signal"
        : "bg-transparent";

  return (
    <tr data-state={state} className={cn("transition-colors", rowClass)}>
      <td className="relative px-4 py-3 sm:px-5">
        <span
          aria-hidden="true"
          className={cn(
            "absolute inset-y-2 left-0 w-px rounded-full",
            markerClass,
          )}
        />
        <p className="font-mono text-xs font-medium text-mist-100">
          {row.warehouse_code}
        </p>
        <p className="mt-0.5 text-[11px] text-mist-500">
          {row.warehouse_name} · {row.warehouse_city}
        </p>
      </td>
      <td className="px-4 py-3">
        <p className="font-mono text-xs font-medium text-mist-100">
          {row.sku_code}
        </p>
        <p className="mt-0.5 text-[11px] text-mist-500">{row.sku_name}</p>
      </td>
      <td className="px-4 py-3 text-right font-mono text-xs tabular-nums text-mist-300">
        {formatQuantity(row.on_hand_qty)}
      </td>
      <td className="px-4 py-3 text-right font-mono text-xs tabular-nums text-mist-300">
        {formatQuantity(row.allocated_qty)}
      </td>
      <td className="px-4 py-3 text-right">
        <span
          className={cn(
            "font-mono text-sm font-medium tabular-nums",
            state === "negative"
              ? "text-danger"
              : state === "low"
                ? "text-signal"
                : "text-mist-100",
          )}
        >
          {formatQuantity(row.available_to_promise)}
        </span>
      </td>
      <td className="px-4 py-3 text-right font-mono text-xs tabular-nums text-mist-300">
        {formatQuantity(row.safety_stock)} / {formatQuantity(row.reorder_point)}
      </td>
      <td className="px-4 py-3">
        <StatusBadge state={state} />
      </td>
    </tr>
  );
}

interface InventoryTableProps {
  readonly rows: readonly Inventory[];
}

/**
 * Warehouse ATP matrix with negative and low-stock highlighting. Filtering is
 * client-side because the Control Tower loads the full 30-row position matrix.
 */
export function InventoryTable({
  rows,
}: InventoryTableProps): ReactElement {
  const [query, setQuery] = useState("");
  const [lowStockOnly, setLowStockOnly] = useState(false);

  const sortedRows = useMemo(
    () =>
      [...rows].sort(
        (left, right) =>
          left.warehouse_code.localeCompare(right.warehouse_code) ||
          left.sku_code.localeCompare(right.sku_code),
      ),
    [rows],
  );

  const negativeCount = rows.filter(
    (row) => inventoryState(row) === "negative",
  ).length;
  const lowCount = rows.filter((row) => inventoryState(row) === "low").length;

  const normalizedQuery = query.trim().toLowerCase();
  const filteredRows = useMemo(
    () =>
      sortedRows.filter((row) => {
        if (lowStockOnly && inventoryState(row) === "healthy") {
          return false;
        }
        if (normalizedQuery.length === 0) {
          return true;
        }
        return [
          row.warehouse_code,
          row.warehouse_name,
          row.warehouse_city,
          row.sku_code,
          row.sku_name,
          row.sku_category,
        ].some((value) => value.toLowerCase().includes(normalizedQuery));
      }),
    [lowStockOnly, normalizedQuery, sortedRows],
  );

  return (
    <div>
      <div className="flex flex-col gap-3 border-b border-line/60 px-4 py-4 sm:px-5 lg:flex-row lg:items-center lg:justify-between">
        <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.12em] text-mist-500">
          <span>{formatQuantity(rows.length)} positions</span>
          <span aria-hidden="true" className="text-line">
            /
          </span>
          <span className={negativeCount > 0 ? "text-danger" : ""}>
            {formatQuantity(negativeCount)} negative ATP
          </span>
          <span aria-hidden="true" className="text-line">
            /
          </span>
          <span className={lowCount > 0 ? "text-signal" : ""}>
            {formatQuantity(lowCount)} low stock
          </span>
        </div>

        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <label className="relative block">
            <span className="sr-only">
              Filter inventory by warehouse or SKU
            </span>
            <Search
              aria-hidden="true"
              className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-mist-500"
            />
            <input
              type="search"
              value={query}
              onChange={(event) => {
                setQuery(event.target.value);
              }}
              placeholder="Filter warehouse or SKU"
              className="w-full rounded-lg border border-line/80 bg-ink-950/70 py-1.5 pl-8 pr-3 text-xs text-mist-200 placeholder:text-mist-500 focus:border-signal/50 focus:outline-none sm:w-56"
            />
          </label>
          <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-line/80 bg-ink-950/60 px-3 py-1.5 text-xs text-mist-300">
            <input
              type="checkbox"
              checked={lowStockOnly}
              onChange={(event) => {
                setLowStockOnly(event.target.checked);
              }}
              className="size-3.5 accent-signal"
            />
            Low stock only
          </label>
        </div>
      </div>

      <div className="overflow-x-auto">
        <table className="w-full min-w-[58rem] border-collapse text-left">
          <caption className="sr-only">
            Warehouse inventory positions with available-to-promise and
            low-stock indicators
          </caption>
          <thead>
            <tr className="border-b border-line/60 bg-ink-950/40 font-mono text-[9px] uppercase tracking-[0.16em] text-mist-500">
              <th scope="col" className="px-4 py-3 font-medium sm:px-5">
                Warehouse
              </th>
              <th scope="col" className="px-4 py-3 font-medium">
                SKU
              </th>
              <th scope="col" className="px-4 py-3 text-right font-medium">
                On hand
              </th>
              <th scope="col" className="px-4 py-3 text-right font-medium">
                Allocated
              </th>
              <th scope="col" className="px-4 py-3 text-right font-medium">
                ATP
              </th>
              <th scope="col" className="px-4 py-3 text-right font-medium">
                Safety / reorder
              </th>
              <th scope="col" className="px-4 py-3 font-medium">
                Status
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line/40">
            {filteredRows.length === 0 ? (
              <tr>
                <td colSpan={7} className="px-5 py-12 text-center">
                  <p className="text-sm text-mist-300">
                    No inventory positions match the current filter.
                  </p>
                  <button
                    type="button"
                    onClick={() => {
                      setQuery("");
                      setLowStockOnly(false);
                    }}
                    className="mt-3 inline-flex items-center rounded-lg border border-line/80 bg-ink-900 px-3 py-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-200 transition-colors hover:border-signal/40 hover:text-signal"
                  >
                    Clear filters
                  </button>
                </td>
              </tr>
            ) : (
              filteredRows.map((row) => (
                <InventoryRow key={row.id} row={row} />
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
