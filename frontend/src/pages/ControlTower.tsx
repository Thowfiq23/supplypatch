import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowUpRight,
  Boxes,
  Clock3,
  LockKeyhole,
  RadioTower,
  RefreshCw,
  ShieldAlert,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import type { ReactElement } from "react";
import { Link } from "react-router-dom";

import { apiClient } from "@/api/client";
import { IncidentQueue } from "@/components/IncidentQueue";
import { InventoryTable } from "@/components/InventoryTable";
import { QueryError } from "@/components/QueryError";
import { cn } from "@/lib/cn";
import { formatQuantity, formatUtcClock } from "@/lib/format";
import type { DashboardSummary } from "@/types/api";

const SUMMARY_QUERY_KEY = ["dashboard-summary"] as const;
const INCIDENT_QUERY_KEY = ["incidents", "control-tower"] as const;
const INVENTORY_QUERY_KEY = ["inventory", "control-tower"] as const;

type KpiTone = "danger" | "signal" | "mint" | "neutral";

const KPI_TONES: Record<
  KpiTone,
  { readonly chip: string; readonly icon: string; readonly accent: string }
> = {
  danger: {
    chip: "border-danger/25 bg-danger/[0.06]",
    icon: "text-danger",
    accent: "from-danger/70",
  },
  signal: {
    chip: "border-signal/25 bg-signal/[0.06]",
    icon: "text-signal",
    accent: "from-signal/70",
  },
  mint: {
    chip: "border-mint/20 bg-mint/[0.05]",
    icon: "text-mint",
    accent: "from-mint/70",
  },
  neutral: {
    chip: "border-line/70 bg-ink-850",
    icon: "text-mist-400",
    accent: "from-mist-500/70",
  },
};

interface KpiCardSpec {
  readonly label: string;
  readonly value: number;
  readonly hint: string;
  readonly icon: LucideIcon;
  readonly tone: KpiTone;
}

function KpiCard({ card }: { readonly card: KpiCardSpec }): ReactElement {
  const Icon = card.icon;
  const tone = KPI_TONES[card.tone];

  return (
    <article className="panel relative overflow-hidden p-4">
      <span
        aria-hidden="true"
        className={cn(
          "absolute inset-x-0 bottom-0 h-px bg-gradient-to-r to-transparent",
          tone.accent,
        )}
      />
      <div className="flex items-start justify-between gap-3">
        <p className="font-mono text-[9px] uppercase tracking-[0.18em] text-mist-500">
          {card.label}
        </p>
        <span
          className={cn(
            "grid size-7 place-items-center rounded-md border",
            tone.chip,
          )}
        >
          <Icon aria-hidden="true" className={cn("size-3.5", tone.icon)} />
        </span>
      </div>
      <p className="mt-3 font-mono text-3xl font-medium tabular-nums text-mist-50">
        {formatQuantity(card.value)}
      </p>
      <p className="mt-1 text-[11px] leading-snug text-mist-500">
        {card.hint}
      </p>
    </article>
  );
}

function KpiBand({ summary }: { readonly summary: DashboardSummary }): ReactElement {
  const cards: readonly KpiCardSpec[] = [
    {
      label: "Open P1",
      value: summary.open_p1,
      hint: "30m SLA · immediate escalation",
      icon: ShieldAlert,
      tone: summary.open_p1 > 0 ? "danger" : "mint",
    },
    {
      label: "Open P2",
      value: summary.open_p2,
      hint: "2h SLA · active resolution queue",
      icon: AlertTriangle,
      tone: summary.open_p2 > 0 ? "signal" : "mint",
    },
    {
      label: "SLA < 30m",
      value: summary.sla_breaching_soon,
      hint: "Breaching within the next 30 minutes",
      icon: Clock3,
      tone: summary.sla_breaching_soon > 0 ? "danger" : "mint",
    },
    {
      label: "Low ATP SKUs",
      value: summary.low_atp_skus,
      hint: "Below reorder point across warehouses",
      icon: Boxes,
      tone: summary.low_atp_skus > 0 ? "signal" : "mint",
    },
    {
      label: "DLQ Failed",
      value: summary.dlq_failed,
      hint: "Partner payloads awaiting replay",
      icon: RadioTower,
      tone: summary.dlq_failed > 0 ? "danger" : "mint",
    },
  ];

  return (
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5">
      {cards.map((card) => (
        <KpiCard key={card.label} card={card} />
      ))}
    </div>
  );
}

function KpiSkeletons(): ReactElement {
  return (
    <div
      aria-hidden="true"
      className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5"
    >
      {Array.from({ length: 5 }, (_, index) => (
        <div key={index} className="panel animate-pulse p-4">
          <div className="h-2 w-20 rounded bg-ink-800" />
          <div className="mt-5 h-8 w-16 rounded bg-ink-800" />
          <div className="mt-3 h-2 w-32 rounded bg-ink-800/80" />
        </div>
      ))}
    </div>
  );
}

function QueueSkeleton(): ReactElement {
  return (
    <div aria-hidden="true" className="divide-y divide-line/50">
      {Array.from({ length: 4 }, (_, index) => (
        <div
          key={index}
          className="flex animate-pulse items-center gap-4 px-4 py-5 sm:px-5"
        >
          <div className="h-5 w-8 rounded border border-line/60 bg-ink-850" />
          <div className="min-w-0 flex-1 space-y-2">
            <div className="h-2 w-36 rounded bg-ink-800" />
            <div className="h-3 w-2/3 rounded bg-ink-800" />
            <div className="h-2 w-1/3 rounded bg-ink-800/80" />
          </div>
          <div className="h-6 w-20 rounded-full bg-ink-800" />
        </div>
      ))}
    </div>
  );
}

function TableSkeleton(): ReactElement {
  return (
    <div aria-hidden="true" className="space-y-2 p-4 sm:p-5">
      {Array.from({ length: 6 }, (_, index) => (
        <div key={index} className="flex animate-pulse items-center gap-4">
          <div className="h-6 w-28 rounded bg-ink-800" />
          <div className="h-6 flex-1 rounded bg-ink-800/70" />
          <div className="h-6 w-12 rounded bg-ink-800" />
          <div className="h-6 w-12 rounded bg-ink-800" />
          <div className="h-6 w-16 rounded bg-ink-800" />
        </div>
      ))}
    </div>
  );
}

/** Control Tower dashboard: KPI band, SLA queue, and warehouse ATP matrix. */
export function ControlTower(): ReactElement {
  const summaryQuery = useQuery({
    queryKey: SUMMARY_QUERY_KEY,
    queryFn: () => apiClient.getDashboardSummary(),
  });
  const incidentsQuery = useQuery({
    queryKey: INCIDENT_QUERY_KEY,
    queryFn: () => apiClient.listIncidents({ limit: 50 }),
  });
  const inventoryQuery = useQuery({
    queryKey: INVENTORY_QUERY_KEY,
    queryFn: () => apiClient.listInventory({ limit: 100 }),
  });

  const isFetching =
    summaryQuery.isFetching ||
    incidentsQuery.isFetching ||
    inventoryQuery.isFetching;
  const lastUpdated = Math.max(
    summaryQuery.dataUpdatedAt,
    incidentsQuery.dataUpdatedAt,
    inventoryQuery.dataUpdatedAt,
  );
  const activeIncidents =
    incidentsQuery.data?.filter((incident) => incident.status !== "RESOLVED")
      .length ?? 0;

  function handleRefresh(): void {
    void Promise.all([
      summaryQuery.refetch(),
      incidentsQuery.refetch(),
      inventoryQuery.refetch(),
    ]);
  }

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-5 border-b border-line/70 pb-6 xl:flex-row xl:items-end xl:justify-between">
        <div className="max-w-3xl">
          <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.18em] text-mist-500">
            <span className="rounded border border-line/80 bg-ink-900 px-1.5 py-0.5">
              OPS-01
            </span>
            <span>Control Tower</span>
            <span aria-hidden="true" className="text-line">
              /
            </span>
            <span className="inline-flex items-center gap-1.5 text-mint">
              <span
                aria-hidden="true"
                className="size-1.5 animate-pulse-soft rounded-full bg-mint"
              />
              Live telemetry
            </span>
          </div>
          <h1 className="mt-3 text-balance text-2xl font-semibold tracking-tight text-mist-50 sm:text-3xl">
            Incident pressure, one screen.
          </h1>
          <p className="mt-2 max-w-2xl text-sm leading-relaxed text-mist-400">
            SLA-sorted incidents, warehouse ATP posture, and dead-letter backlog
            for the SupplyPatch sandbox. Countdowns tick locally while the KPI
            band reflects the latest API snapshot.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <div className="rounded-lg border border-line/70 bg-ink-900/70 px-3 py-2">
            <p className="font-mono text-[9px] uppercase tracking-[0.16em] text-mist-500">
              Last sync
            </p>
            <p className="mt-0.5 font-mono text-xs tabular-nums text-mist-200">
              {lastUpdated > 0
                ? `${formatUtcClock(lastUpdated)} UTC`
                : "Awaiting telemetry"}
            </p>
          </div>
          <button
            type="button"
            aria-label="Refresh control tower"
            onClick={handleRefresh}
            disabled={isFetching}
            className="inline-flex items-center gap-2 rounded-lg border border-line/80 bg-ink-900 px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-200 transition-colors hover:border-signal/40 hover:text-signal disabled:cursor-not-allowed disabled:opacity-60"
          >
            <RefreshCw
              aria-hidden="true"
              className={cn("size-3.5", isFetching && "animate-spin")}
            />
            {isFetching ? "Syncing" : "Refresh"}
          </button>
        </div>
      </header>

      <section
        aria-labelledby="kpi-heading"
        aria-busy={summaryQuery.isPending}
        className="space-y-3"
      >
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <p className="eyebrow">KPI band</p>
            <h2
              id="kpi-heading"
              className="mt-1 text-lg font-medium text-mist-50"
            >
              Operating pressure
            </h2>
          </div>
          {summaryQuery.data === undefined ? null : (
            <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-mist-500">
              {formatQuantity(summaryQuery.data.total_open)} open / P3{" "}
              {formatQuantity(summaryQuery.data.open_p3)}
            </p>
          )}
        </div>

        {summaryQuery.isPending ? (
          <KpiSkeletons />
        ) : summaryQuery.isError ? (
          <QueryError
            title="Dashboard summary unavailable"
            error={summaryQuery.error}
            onRetry={() => {
              void summaryQuery.refetch();
            }}
          />
        ) : (
          <KpiBand summary={summaryQuery.data} />
        )}
      </section>

      <section
        aria-labelledby="incident-queue-heading"
        className="panel overflow-hidden"
      >
        <div className="flex flex-wrap items-end justify-between gap-3 border-b border-line/60 px-4 py-4 sm:px-5">
          <div>
            <p className="eyebrow">Response queue</p>
            <h2
              id="incident-queue-heading"
              className="mt-1 text-lg font-medium text-mist-50"
            >
              SLA-sorted incidents
            </h2>
          </div>
          <div className="flex flex-wrap items-center gap-3 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-500">
            <span
              className={cn(
                "inline-flex items-center gap-1.5",
                activeIncidents > 0 && "text-signal",
              )}
            >
              <span
                aria-hidden="true"
                className="size-1.5 animate-pulse-soft rounded-full bg-current"
              />
              {formatQuantity(activeIncidents)} active
            </span>
            <span aria-hidden="true" className="text-line">
              /
            </span>
            <Link
              to="/chaos"
              className="inline-flex items-center gap-1 text-mist-400 transition-colors hover:text-signal"
            >
              Inject fault
              <ArrowUpRight aria-hidden="true" className="size-3" />
            </Link>
          </div>
        </div>

        <div aria-busy={incidentsQuery.isPending}>
          {incidentsQuery.isPending ? (
            <QueueSkeleton />
          ) : incidentsQuery.isError ? (
            <QueryError
              className="m-4 sm:m-5"
              title="Incident queue unavailable"
              error={incidentsQuery.error}
              onRetry={() => {
                void incidentsQuery.refetch();
              }}
            />
          ) : (
            <IncidentQueue incidents={incidentsQuery.data} />
          )}
        </div>
      </section>

      <section
        aria-labelledby="inventory-heading"
        className="panel overflow-hidden"
      >
        <div className="flex flex-wrap items-end justify-between gap-3 border-b border-line/60 px-4 py-4 sm:px-5">
          <div>
            <p className="eyebrow">Warehouse posture</p>
            <h2
              id="inventory-heading"
              className="mt-1 text-lg font-medium text-mist-50"
            >
              Inventory &amp; ATP matrix
            </h2>
          </div>
          <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
            ATP = on hand − allocated
          </p>
        </div>

        <div aria-busy={inventoryQuery.isPending}>
          {inventoryQuery.isPending ? (
            <TableSkeleton />
          ) : inventoryQuery.isError ? (
            <QueryError
              className="m-4 sm:m-5"
              title="Inventory matrix unavailable"
              error={inventoryQuery.error}
              onRetry={() => {
                void inventoryQuery.refetch();
              }}
            />
          ) : (
            <InventoryTable rows={inventoryQuery.data} />
          )}
        </div>
      </section>

      <footer className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-dashed border-line/70 px-4 py-3 font-mono text-[9px] uppercase tracking-[0.16em] text-mist-500">
        <span className="inline-flex items-center gap-2">
          <LockKeyhole aria-hidden="true" className="size-3.5 text-mint" />
          Read-only telemetry · writes require dry-run approval
        </span>
        <span>Correlation IDs surface on every API failure</span>
      </footer>
    </div>
  );
}
