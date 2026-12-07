import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  ArrowUpRight,
  Boxes,
  CheckCircle2,
  FileWarning,
  Loader2,
  LockKeyhole,
  RotateCcw,
  ShieldAlert,
  Timer,
  Warehouse,
  Zap,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { useState, type ReactElement } from "react";
import { Link } from "react-router-dom";

import { apiClient, ApiError } from "@/api/client";
import { QueryError } from "@/components/QueryError";
import { cn } from "@/lib/cn";
import { formatQuantity } from "@/lib/format";
import type {
  ChaosResetResponse,
  ChaosScenarioId,
  ChaosTriggerResponse,
  Severity,
} from "@/types/api";

interface ChaosScenarioSpec {
  readonly id: ChaosScenarioId;
  readonly title: string;
  readonly severity: Severity;
  readonly sla: string;
  readonly errorCode: string;
  readonly description: string;
  readonly signal: string;
  readonly remediation: string;
  readonly target: string;
  readonly icon: LucideIcon;
}

const SEVERITY_STYLES: Record<Severity, string> = {
  P1: "border-danger/30 bg-danger/[0.08] text-danger",
  P2: "border-signal/30 bg-signal/[0.08] text-signal",
  P3: "border-mint/25 bg-mint/[0.06] text-mint",
};

const SCENARIOS: readonly ChaosScenarioSpec[] = [
  {
    id: "INC-01",
    title: "Inventory allocation lock contention",
    severity: "P1",
    sla: "30m SLA",
    errorCode: "DB_LOCK_TIMEOUT",
    description:
      "Holds SELECT ... FOR UPDATE on WH-CHN-01 / SKU-1001, then leaves concurrent allocations stuck behind the lock until its 120s TTL expires.",
    signal: "Lock waiters and orders stuck in ALLOCATING",
    remediation: "RELEASE_STALE_LOCK_AND_REQUEUE",
    target: "WH-CHN-01 / SKU-1001",
    icon: LockKeyhole,
  },
  {
    id: "INC-02",
    title: "Orphaned allocation & negative ATP drift",
    severity: "P1",
    sla: "30m SLA",
    errorCode: "ATP_INVARIANT_BREACH",
    description:
      "Cancels an allocated order without releasing its inventory reservation, driving available-to-promise below zero and blocking the pick wave.",
    signal: "Negative ATP and allocation drift",
    remediation: "RECONCILE_ALLOCATED_INVENTORY",
    target: "WH-CHN-01 inventory position",
    icon: Boxes,
  },
  {
    id: "INC-03",
    title: "Malformed partner EDI payloads",
    severity: "P2",
    sla: "2h SLA",
    errorCode: "EDI_SCHEMA_VALIDATION_FAILED",
    description:
      "Persists three invalid ERP payloads in integration_dlq: a non-integer quantity, an unknown SKU code, and a missing ship-to city.",
    signal: "Failed DLQ rows with validation errors",
    remediation: "PATCH_AND_REPLAY_DLQ",
    target: "integration_dlq",
    icon: FileWarning,
  },
  {
    id: "INC-04",
    title: "Slow batch query & statement timeout",
    severity: "P2",
    sla: "2h SLA",
    errorCode: "QUERY_TIMEOUT_EXCEEDED",
    description:
      "Runs a wildcard scan past the 3000ms read-only statement timeout, stalling the dispatch monitor and surfacing sequential-scan advice.",
    signal: "Stalled dispatch monitor and seq scans",
    remediation: "CLEAR_STALLED_BATCH_AND_INDEX_ADVICE",
    target: "dispatch-monitor batch job",
    icon: Timer,
  },
  {
    id: "INC-05",
    title: "Primary warehouse stockout & SLA risk",
    severity: "P2",
    sla: "2h SLA",
    errorCode: "STOCKOUT_ALLOCATION_FAILED",
    description:
      "Drops Chennai on-hand stock below safety stock as an expedited order arrives, backordering the order with less than 45 minutes of SLA remaining.",
    signal: "Backordered expedited order and SLA risk",
    remediation: "REROUTE_ORDER_WAREHOUSE",
    target: "WH-CHN-01 / SKU-1008",
    icon: Warehouse,
  },
];

interface ScenarioCardProps {
  readonly scenario: ChaosScenarioSpec;
  readonly result: ChaosTriggerResponse | undefined;
  readonly isTriggering: boolean;
  readonly isDisabled: boolean;
  readonly onTrigger: (scenarioId: ChaosScenarioId) => void;
}

function ScenarioCard({
  scenario,
  result,
  isTriggering,
  isDisabled,
  onTrigger,
}: ScenarioCardProps): ReactElement {
  const Icon = scenario.icon;

  return (
    <article
      aria-busy={isTriggering}
      className={cn(
        "panel relative flex flex-col overflow-hidden p-5 transition-colors",
        result === undefined ? "hover:border-line" : "border-mint/30",
      )}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-center gap-2">
          <span
            className={cn(
              "inline-flex items-center rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold tracking-[0.08em]",
              SEVERITY_STYLES[scenario.severity],
            )}
          >
            {scenario.severity}
          </span>
          <span className="rounded border border-line/70 bg-ink-850 px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
            {scenario.sla}
          </span>
        </div>
        <span className="font-mono text-[10px] uppercase tracking-[0.18em] text-mist-500">
          {scenario.id}
        </span>
      </div>

      <div className="mt-4 flex items-start gap-3">
        <span className="grid size-9 shrink-0 place-items-center rounded-lg border border-signal/20 bg-signal/[0.06] text-signal">
          <Icon aria-hidden="true" className="size-4" />
        </span>
        <div className="min-w-0">
          <h3 className="text-sm font-medium text-mist-50">{scenario.title}</h3>
          <p className="mt-1.5 text-xs leading-relaxed text-mist-400">
            {scenario.description}
          </p>
        </div>
      </div>

      <dl className="mt-4 space-y-2 border-t border-line/60 pt-3 text-[11px]">
        <div className="flex items-baseline justify-between gap-3">
          <dt className="shrink-0 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
            Signal
          </dt>
          <dd className="text-right text-mist-300">{scenario.signal}</dd>
        </div>
        <div className="flex items-baseline justify-between gap-3">
          <dt className="shrink-0 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
            Error code
          </dt>
          <dd className="text-right font-mono text-[10px] text-mist-200">
            {scenario.errorCode}
          </dd>
        </div>
        <div className="flex items-baseline justify-between gap-3">
          <dt className="shrink-0 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
            Patch path
          </dt>
          <dd className="text-right font-mono text-[10px] text-signal/90">
            {scenario.remediation}
          </dd>
        </div>
        <div className="flex items-baseline justify-between gap-3">
          <dt className="shrink-0 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
            Target
          </dt>
          <dd className="text-right font-mono text-[10px] text-mist-300">
            {scenario.target}
          </dd>
        </div>
      </dl>

      {result === undefined ? null : (
        <div className="mt-3 rounded-lg border border-mint/20 bg-mint/[0.04] px-3 py-2">
          <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-mint">
            Injected · {result.incident_key}
          </p>
          <Link
            to={`/incidents/${encodeURIComponent(result.incident_id)}`}
            className="mt-1 inline-flex items-center gap-1 text-[11px] text-mist-300 transition-colors hover:text-mint"
          >
            Inspect incident
            <ArrowUpRight aria-hidden="true" className="size-3" />
          </Link>
        </div>
      )}

      <div className="mt-auto pt-4">
        <button
          type="button"
          onClick={() => {
            onTrigger(scenario.id);
          }}
          disabled={isDisabled}
          className={cn(
            "inline-flex w-full items-center justify-center gap-2 rounded-lg border px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] transition-colors",
            result === undefined
              ? "border-signal/30 bg-signal/[0.08] text-signal hover:border-signal/60 hover:bg-signal/[0.12]"
              : "border-line/80 bg-ink-850 text-mist-200 hover:border-mint/40 hover:text-mint",
            isDisabled && "cursor-not-allowed opacity-50",
          )}
        >
          {isTriggering ? (
            <Loader2 aria-hidden="true" className="size-3.5 animate-spin" />
          ) : (
            <Zap aria-hidden="true" className="size-3.5" />
          )}
          {isTriggering
            ? "Injecting fault"
            : result === undefined
              ? "Trigger fault"
              : "Re-inject fault"}
        </button>
      </div>
    </article>
  );
}

function ResetSummary({
  data,
}: {
  readonly data: ChaosResetResponse;
}): ReactElement {
  const items = [
    { label: "Inventory rows", value: data.restored_inventory_rows },
    { label: "Orders removed", value: data.removed_orders },
    { label: "DLQ rows", value: data.cleared_dlq_rows },
    { label: "Incident logs", value: data.cleared_incident_logs },
    { label: "Triage runs", value: data.cleared_triage_runs },
  ];

  return (
    <section
      role="status"
      aria-labelledby="reset-summary-heading"
      className="rounded-xl border border-mint/25 bg-mint/[0.05] p-4 sm:p-5"
    >
      <div className="flex items-center gap-2">
        <CheckCircle2 aria-hidden="true" className="size-4 text-mint" />
        <h2
          id="reset-summary-heading"
          className="font-mono text-[10px] uppercase tracking-[0.18em] text-mint"
        >
          Sandbox reset complete
        </h2>
      </div>
      <dl className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-5">
        {items.map((item) => (
          <div key={item.label}>
            <dt className="font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
              {item.label}
            </dt>
            <dd className="mt-1 font-mono text-xl tabular-nums text-mist-50">
              {formatQuantity(item.value)}
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

/** Chaos Lab: five deterministic injections plus a guarded sandbox reset. */
export function ChaosLab(): ReactElement {
  const queryClient = useQueryClient();
  const [results, setResults] = useState<
    Partial<Record<ChaosScenarioId, ChaosTriggerResponse>>
  >({});
  const [confirmReset, setConfirmReset] = useState(false);

  function invalidateOperationalQueries(): void {
    void queryClient.invalidateQueries({ queryKey: ["dashboard-summary"] });
    void queryClient.invalidateQueries({ queryKey: ["incidents"] });
    void queryClient.invalidateQueries({ queryKey: ["inventory"] });
    void queryClient.invalidateQueries({ queryKey: ["dlq"] });
  }

  const triggerMutation = useMutation({
    mutationFn: (scenarioId: ChaosScenarioId) =>
      apiClient.triggerChaos(scenarioId),
    onSuccess: (result) => {
      setResults((current) => ({
        ...current,
        [result.scenario_id]: result,
      }));
      invalidateOperationalQueries();
    },
  });

  const resetMutation = useMutation({
    mutationFn: () => apiClient.resetChaos(),
    onSuccess: () => {
      setResults({});
      setConfirmReset(false);
      triggerMutation.reset();
      invalidateOperationalQueries();
    },
  });

  const pendingScenario = triggerMutation.isPending
    ? triggerMutation.variables
    : undefined;
  const isInteractionLocked =
    triggerMutation.isPending || resetMutation.isPending;

  function handleReset(): void {
    if (!confirmReset) {
      setConfirmReset(true);
      return;
    }
    resetMutation.mutate();
  }

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-5 border-b border-line/70 pb-6 xl:flex-row xl:items-end xl:justify-between">
        <div className="max-w-3xl">
          <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.18em] text-mist-500">
            <span className="rounded border border-line/80 bg-ink-900 px-1.5 py-0.5">
              LAB-05
            </span>
            <span>Chaos Lab</span>
            <span aria-hidden="true" className="text-line">
              /
            </span>
            <span className="text-signal">Deterministic faults</span>
          </div>
          <h1 className="mt-3 text-balance text-2xl font-semibold tracking-tight text-mist-50 sm:text-3xl">
            Break the sandbox. Keep the guardrails.
          </h1>
          <p className="mt-2 max-w-2xl text-sm leading-relaxed text-mist-400">
            Inject any of five seeded supply-chain failures, then watch the
            Control Tower react. Every trigger is deterministic, reset-scoped,
            and gated behind the backend kill switch.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 font-mono text-[9px] uppercase tracking-[0.14em]">
          <span className="inline-flex items-center gap-2 rounded-full border border-mint/20 bg-mint/[0.06] px-2.5 py-1 text-mint">
            <span
              aria-hidden="true"
              className="size-1.5 animate-pulse-soft rounded-full bg-mint"
            />
            Sandbox profile
          </span>
          <span className="inline-flex items-center gap-2 rounded-full border border-signal/25 bg-signal/[0.06] px-2.5 py-1 text-signal">
            <LockKeyhole aria-hidden="true" className="size-3" />
            ENABLE_CHAOS_LAB gate
          </span>
        </div>
      </header>

      <section
        aria-labelledby="sandbox-controls-heading"
        className="panel flex flex-col gap-4 p-4 sm:p-5 xl:flex-row xl:items-center xl:justify-between"
      >
        <div className="flex items-start gap-3">
          <span className="grid size-9 shrink-0 place-items-center rounded-lg border border-signal/25 bg-signal/[0.06] text-signal">
            <ShieldAlert aria-hidden="true" className="size-4" />
          </span>
          <div>
            <h2
              id="sandbox-controls-heading"
              className="text-sm font-medium text-mist-50"
            >
              Sandbox controls
            </h2>
            <p className="mt-1 text-xs leading-relaxed text-mist-400">
              Reset releases managed locks, clears chaos-created orders and DLQ
              rows, and restores baseline inventory. Patch audit history is
              never removed.
            </p>
            <p className="mt-2 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
              Kill switch:{" "}
              <span className="text-signal">ENABLE_CHAOS_LAB=true</span> required
              to expose routes
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {confirmReset ? (
            <>
              <p role="status" className="text-xs text-signal">
                Confirm reset of sandbox state?
              </p>
              <button
                type="button"
                onClick={handleReset}
                disabled={resetMutation.isPending}
                className="inline-flex items-center gap-2 rounded-lg border border-danger/40 bg-danger/[0.1] px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-danger transition-colors hover:bg-danger/[0.16] disabled:cursor-not-allowed disabled:opacity-60"
              >
                {resetMutation.isPending ? (
                  <Loader2
                    aria-hidden="true"
                    className="size-3.5 animate-spin"
                  />
                ) : (
                  <RotateCcw aria-hidden="true" className="size-3.5" />
                )}
                {resetMutation.isPending ? "Resetting" : "Confirm reset"}
              </button>
              <button
                type="button"
                onClick={() => {
                  setConfirmReset(false);
                }}
                disabled={resetMutation.isPending}
                className="rounded-lg border border-line/80 bg-ink-900 px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-300 transition-colors hover:text-mist-50 disabled:cursor-not-allowed disabled:opacity-60"
              >
                Cancel
              </button>
            </>
          ) : (
            <button
              type="button"
              onClick={handleReset}
              disabled={isInteractionLocked}
              className="inline-flex items-center gap-2 rounded-lg border border-line/80 bg-ink-900 px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-200 transition-colors hover:border-danger/40 hover:text-danger disabled:cursor-not-allowed disabled:opacity-60"
            >
              <RotateCcw aria-hidden="true" className="size-3.5" />
              Reset sandbox
            </button>
          )}
        </div>
      </section>

      {triggerMutation.isError ? (
        <div className="space-y-2">
          <QueryError
            title={`Injection failed for ${triggerMutation.variables}`}
            error={triggerMutation.error}
          />
          {triggerMutation.error instanceof ApiError &&
          triggerMutation.error.status === 404 ? (
            <p className="px-1 font-mono text-[10px] uppercase tracking-[0.12em] text-signal">
              Chaos routes appear unmounted. Set ENABLE_CHAOS_LAB=true and
              restart the API.
            </p>
          ) : null}
        </div>
      ) : null}

      {triggerMutation.isSuccess ? (
        <div
          role="status"
          className="rounded-xl border border-mint/25 bg-mint/[0.05] p-4"
        >
          <div className="flex items-start gap-3">
            <CheckCircle2
              aria-hidden="true"
              className="mt-0.5 size-4 shrink-0 text-mint"
            />
            <div>
              <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-mint">
                Injected {triggerMutation.data.scenario_id} ·{" "}
                {triggerMutation.data.incident_key}
              </p>
              <p className="mt-1 text-sm text-mist-200">
                {triggerMutation.data.summary}
              </p>
              <Link
                to={`/incidents/${encodeURIComponent(triggerMutation.data.incident_id)}`}
                className="mt-2 inline-flex items-center gap-1 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-300 transition-colors hover:text-mint"
              >
                Open triage console
                <ArrowUpRight aria-hidden="true" className="size-3" />
              </Link>
            </div>
          </div>
        </div>
      ) : null}

      {resetMutation.isError ? (
        <QueryError
          title="Sandbox reset failed"
          error={resetMutation.error}
        />
      ) : null}

      {resetMutation.isSuccess ? (
        <ResetSummary data={resetMutation.data} />
      ) : null}

      <section aria-labelledby="scenario-heading" className="space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <p className="eyebrow">Fault catalogue</p>
            <h2
              id="scenario-heading"
              className="mt-1 text-lg font-medium text-mist-50"
            >
              Five deterministic scenarios
            </h2>
          </div>
          <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-mist-500">
            INC-01 → INC-05 / serialized injectors
          </p>
        </div>

        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {SCENARIOS.map((scenario) => (
            <ScenarioCard
              key={scenario.id}
              scenario={scenario}
              result={results[scenario.id]}
              isTriggering={pendingScenario === scenario.id}
              isDisabled={isInteractionLocked}
              onTrigger={(scenarioId) => {
                triggerMutation.mutate(scenarioId);
              }}
            />
          ))}
        </div>
      </section>
    </div>
  );
}
