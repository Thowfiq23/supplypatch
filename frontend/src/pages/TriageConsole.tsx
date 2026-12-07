import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft,
  BookOpenCheck,
  CheckCircle2,
  ChevronDown,
  Circle,
  DatabaseZap,
  FileText,
  Gauge,
  Loader2,
  LockKeyhole,
  Play,
  Radar,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  XCircle,
} from "lucide-react";
import { useState, type ReactElement } from "react";
import { Link, useParams } from "react-router-dom";

import { apiClient } from "@/api/client";
import { DryRunDiffViewer } from "@/components/DryRunDiffViewer";
import { LogViewer } from "@/components/LogViewer";
import { QueryError } from "@/components/QueryError";
import { RcaDrawer } from "@/components/RcaDrawer";
import { cn } from "@/lib/cn";
import { formatQuantity, formatUtcDateTime } from "@/lib/format";
import type {
  BlastRadius,
  DiagnosticQueryResult,
  IncidentDetail,
  IncidentLog,
  IncidentStatus,
  JsonValue,
  RunbookSearchResult,
  Severity,
  TriageNodeTrace,
  TriageRun,
} from "@/types/api";

const PIPELINE_STEPS = [
  {
    node: "collect_context",
    label: "Collect context",
    hint: "Incident, logs, evidence",
  },
  {
    node: "run_readonly_diagnostics",
    label: "Run diagnostics",
    hint: "Guarded SELECT probes",
  },
  {
    node: "retrieve_runbooks",
    label: "Retrieve SOPs",
    hint: "Hybrid knowledge search",
  },
  {
    node: "synthesize_triage_plan",
    label: "Synthesize plan",
    hint: "Schema-locked LLM output",
  },
  {
    node: "safety_critic_gate",
    label: "Safety critic",
    hint: "Deterministic guardrail",
  },
] as const;

const SEVERITY_STYLES: Record<Severity, string> = {
  P1: "border-danger/30 bg-danger/[0.08] text-danger",
  P2: "border-signal/30 bg-signal/[0.08] text-signal",
  P3: "border-mint/25 bg-mint/[0.06] text-mint",
};

const STATUS_STYLES: Record<IncidentStatus, string> = {
  OPEN: "border-mist-500/30 bg-ink-800 text-mist-200",
  TRIAGING: "border-signal/30 bg-signal/[0.08] text-signal",
  PATCH_READY: "border-mint/30 bg-mint/[0.08] text-mint",
  RESOLVED: "border-mint/20 bg-mint/[0.05] text-mint/80",
};

const ACTION_LABELS: Record<string, string> = {
  RELEASE_STALE_LOCK_AND_REQUEUE: "Release stale lock & requeue",
  RECONCILE_ALLOCATED_INVENTORY: "Reconcile allocated inventory",
  PATCH_AND_REPLAY_DLQ: "Patch & replay DLQ payload",
  REROUTE_ORDER_WAREHOUSE: "Reroute order warehouse",
  CLEAR_STALLED_BATCH_AND_INDEX_ADVICE: "Clear stalled batch & advise index",
  MANUAL_ESCALATION_ONLY: "Manual escalation only",
};

type StepState = "completed" | "failed" | "active" | "pending";

const STEP_STATE_LABELS: Record<StepState, string> = {
  completed: "Complete",
  failed: "Failed",
  active: "Running",
  pending: "Pending",
};

function resolveStepStates(
  trace: readonly TriageNodeTrace[],
  isRunning: boolean,
  isError: boolean,
): readonly StepState[] {
  const traceByNode = new Map(trace.map((entry) => [entry.node, entry]));
  let activeAssigned = false;

  return PIPELINE_STEPS.map((step) => {
    const entry = traceByNode.get(step.node);
    if (entry !== undefined) {
      return entry.status;
    }
    if ((isRunning || isError) && !activeAssigned) {
      activeAssigned = true;
      return isError ? "failed" : "active";
    }
    return "pending";
  });
}

function StepIcon({ state }: { readonly state: StepState }): ReactElement {
  if (state === "completed") {
    return <CheckCircle2 aria-hidden="true" className="size-4 text-mint" />;
  }
  if (state === "failed") {
    return <XCircle aria-hidden="true" className="size-4 text-danger" />;
  }
  if (state === "active") {
    return (
      <Loader2 aria-hidden="true" className="size-4 animate-spin text-signal" />
    );
  }
  return <Circle aria-hidden="true" className="size-4 text-mist-500" />;
}

function stepCardStyles(state: StepState): string {
  if (state === "completed") {
    return "border-mint/25 bg-mint/[0.045]";
  }
  if (state === "failed") {
    return "border-danger/30 bg-danger/[0.06]";
  }
  if (state === "active") {
    return "border-signal/35 bg-signal/[0.07]";
  }
  return "border-line/70 bg-ink-950/40";
}

function formatCellValue(value: JsonValue | undefined): string {
  if (value === undefined) {
    return "—";
  }
  if (value === null) {
    return "null";
  }
  if (typeof value === "object") {
    return JSON.stringify(value);
  }
  return String(value);
}

function formatParameterValue(value: string | number | boolean): string {
  return String(value);
}

interface PipelinePanelProps {
  readonly incident: IncidentDetail;
  readonly triage: TriageRun | undefined;
  readonly trace: readonly TriageNodeTrace[];
  readonly isRunning: boolean;
  readonly isError: boolean;
  readonly error: unknown;
  readonly onRunTriage: () => void;
}

function PipelinePanel({
  incident,
  triage,
  trace,
  isRunning,
  isError,
  error,
  onRunTriage,
}: PipelinePanelProps): ReactElement {
  const displayTrace = isRunning ? [] : trace;
  const stepStates = resolveStepStates(displayTrace, isRunning, isError);
  const isResolved = incident.status === "RESOLVED";

  const pipelineTone = isRunning
    ? "running"
    : isError
      ? "failed"
      : triage === undefined
        ? "idle"
        : triage.critic_status === "APPROVED_FOR_DRYRUN"
          ? "approved"
          : "blocked";

  const pipelineCopy: Record<typeof pipelineTone, string> = {
    idle: "Awaiting run",
    running: "Pipeline running",
    failed: "Pipeline failed",
    approved: "Approved for dry-run",
    blocked: "Safety blocked",
  };

  return (
    <section
      aria-labelledby="pipeline-heading"
      aria-busy={isRunning}
      className="panel overflow-hidden"
    >
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line/60 px-4 py-4 sm:px-5">
        <div>
          <p className="eyebrow">Five-node graph</p>
          <h2
            id="pipeline-heading"
            className="mt-1 text-lg font-medium text-mist-50"
          >
            Triage pipeline
          </h2>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span
            className={cn(
              "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono text-[9px] uppercase tracking-[0.14em]",
              pipelineTone === "approved" &&
                "border-mint/25 bg-mint/[0.06] text-mint",
              pipelineTone === "blocked" &&
                "border-danger/30 bg-danger/[0.07] text-danger",
              pipelineTone === "running" &&
                "border-signal/30 bg-signal/[0.07] text-signal",
              pipelineTone === "failed" &&
                "border-danger/30 bg-danger/[0.07] text-danger",
              pipelineTone === "idle" &&
                "border-line/70 bg-ink-850 text-mist-500",
            )}
          >
            {pipelineTone === "approved" ? (
              <ShieldCheck aria-hidden="true" className="size-3" />
            ) : pipelineTone === "blocked" || pipelineTone === "failed" ? (
              <ShieldAlert aria-hidden="true" className="size-3" />
            ) : pipelineTone === "running" ? (
              <Loader2 aria-hidden="true" className="size-3 animate-spin" />
            ) : (
              <Circle aria-hidden="true" className="size-3" />
            )}
            {pipelineCopy[pipelineTone]}
          </span>
          <button
            type="button"
            onClick={onRunTriage}
            disabled={isRunning || isResolved}
            className="inline-flex items-center gap-1.5 rounded-lg border border-signal/30 bg-signal/[0.08] px-2.5 py-1.5 font-mono text-[9px] uppercase tracking-[0.14em] text-signal transition-colors hover:border-signal/60 hover:bg-signal/[0.12] disabled:cursor-not-allowed disabled:opacity-40"
          >
            {isRunning ? (
              <Loader2 aria-hidden="true" className="size-3 animate-spin" />
            ) : (
              <Play aria-hidden="true" className="size-3" />
            )}
            {isRunning
              ? "Running triage"
              : triage === undefined
                ? "Run triage"
                : "Re-run triage"}
          </button>
        </div>
      </div>

      <div className="space-y-4 p-4 sm:p-5">
        <ol className="grid gap-2 sm:grid-cols-5">
          {PIPELINE_STEPS.map((step, index) => {
            const state = stepStates[index] ?? "pending";
            const traceEntry = trace.find((entry) => entry.node === step.node);

            return (
              <li
                key={step.node}
                aria-current={state === "active" ? "step" : undefined}
                className={cn(
                  "rounded-lg border p-3 transition-colors",
                  stepCardStyles(state),
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5">
                    <StepIcon state={state} />
                    <span className="font-mono text-[9px] uppercase tracking-[0.16em] text-mist-500">
                      0{index + 1}
                    </span>
                  </span>
                  <span
                    className={cn(
                      "font-mono text-[9px] uppercase tracking-[0.12em]",
                      state === "completed"
                        ? "text-mint"
                        : state === "failed"
                          ? "text-danger"
                          : state === "active"
                            ? "text-signal"
                            : "text-mist-500",
                    )}
                  >
                    {STEP_STATE_LABELS[state]}
                  </span>
                </div>
                <p className="mt-2 text-xs font-medium text-mist-100">
                  {step.label}
                </p>
                <p className="mt-0.5 text-[10px] leading-snug text-mist-500">
                  {step.hint}
                </p>
                <p className="mt-1.5 font-mono text-[9px] uppercase tracking-[0.1em] text-mist-500">
                  {traceEntry === undefined
                    ? "No trace yet"
                    : `${formatQuantity(traceEntry.duration_ms)} ms`}
                </p>
              </li>
            );
          })}
        </ol>

        {triage === undefined ? (
          <p className="rounded-lg border border-dashed border-line/70 bg-ink-950/30 px-3 py-2.5 text-xs leading-relaxed text-mist-400">
            {isResolved
              ? "This incident is resolved. Historical evidence remains readable, but new triage runs are disabled."
              : "Run the pipeline to collect evidence, execute read-only diagnostics, retrieve cited SOPs, synthesize a plan, and pass the deterministic safety critic."}
          </p>
        ) : (
          <div className="grid gap-2 rounded-lg border border-line/60 bg-ink-950/35 p-3 sm:grid-cols-2">
            <div>
              <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
                Model
              </p>
              <p className="mt-1 break-all text-xs text-mist-200">
                <span className="font-mono uppercase text-signal">
                  {triage.llm_provider}
                </span>{" "}
                / {triage.llm_model}
              </p>
            </div>
            <div>
              <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
                Run
              </p>
              <p className="mt-1 text-xs text-mist-200">
                {formatQuantity(triage.duration_ms)} ms ·{" "}
                {formatUtcDateTime(triage.created_at)}
              </p>
            </div>
          </div>
        )}

        {isError ? (
          <QueryError
            title="Triage pipeline failed"
            error={error}
            onRetry={onRunTriage}
            retryLabel="Retry triage"
          />
        ) : null}
      </div>
    </section>
  );
}

function DiagnosticsPanel({
  triage,
}: {
  readonly triage: TriageRun | undefined;
}): ReactElement {
  const queries = triage?.diagnostic_results.queries ?? [];
  const failedCount = queries.filter((query) => query.status === "failed").length;

  return (
    <section
      aria-labelledby="diagnostics-heading"
      className="panel overflow-hidden"
    >
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line/60 px-4 py-4 sm:px-5">
        <div>
          <p className="eyebrow">Read-only evidence</p>
          <h2
            id="diagnostics-heading"
            className="mt-1 text-lg font-medium text-mist-50"
          >
            SQL diagnostic tables
          </h2>
        </div>
        <div className="flex flex-wrap items-center gap-2 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
          <span className="rounded border border-line/70 bg-ink-850 px-1.5 py-0.5">
            readonly
          </span>
          <span className="rounded border border-line/70 bg-ink-850 px-1.5 py-0.5">
            limit 100
          </span>
          <span className="rounded border border-line/70 bg-ink-850 px-1.5 py-0.5">
            3s timeout
          </span>
        </div>
      </div>

      <div className="space-y-3 p-4 sm:p-5">
        {triage === undefined ? (
          <div className="flex items-start gap-3 rounded-lg border border-dashed border-line/70 bg-ink-950/30 px-3 py-4">
            <DatabaseZap
              aria-hidden="true"
              className="mt-0.5 size-4 shrink-0 text-mist-500"
            />
            <p className="text-xs leading-relaxed text-mist-400">
              Diagnostics unlock after triage. Every probe is a whitelisted
              SELECT validated by the SQL AST guard before it reaches the
              read-only PostgreSQL role.
            </p>
          </div>
        ) : queries.length === 0 ? (
          <p className="rounded-lg border border-dashed border-line/70 px-3 py-4 text-xs text-mist-400">
            The triage run returned no diagnostic queries.
          </p>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-3 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
              <span>{formatQuantity(queries.length)} probes</span>
              <span aria-hidden="true" className="text-line">
                /
              </span>
              <span className={failedCount > 0 ? "text-danger" : "text-mint"}>
                {formatQuantity(failedCount)} failed
              </span>
              <span className="normal-case tracking-normal text-mist-500">
                {triage.diagnostic_results.scenario_code ?? "MANUAL SCENARIO"}
              </span>
            </div>
            {queries.map((query) => (
              <DiagnosticQueryCard key={query.template_code} query={query} />
            ))}
          </>
        )}
      </div>
    </section>
  );
}

function DiagnosticQueryCard({
  query,
}: {
  readonly query: DiagnosticQueryResult;
}): ReactElement {
  const result = query.result;
  const isOk = query.status === "ok" && result !== null;

  return (
    <article className="overflow-hidden rounded-lg border border-line/60 bg-ink-950/35">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line/60 px-3 py-2.5">
        <div className="min-w-0">
          <p className="truncate text-xs font-medium text-mist-100">
            {query.title}
          </p>
          <p className="mt-0.5 font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
            {query.template_code} / {query.blast_radius_role}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2 font-mono text-[9px] uppercase tracking-[0.12em]">
          <span
            className={cn(
              "rounded border px-1.5 py-0.5",
              query.status === "ok"
                ? "border-mint/25 bg-mint/[0.06] text-mint"
                : query.status === "failed"
                  ? "border-danger/30 bg-danger/[0.07] text-danger"
                  : "border-line/70 bg-ink-850 text-mist-500",
            )}
          >
            {query.status}
          </span>
          {isOk ? (
            <span className="text-mist-500">
              {formatQuantity(result.row_count)} rows /{" "}
              {result.duration_ms.toFixed(1)} ms
            </span>
          ) : null}
        </div>
      </div>

      {isOk ? (
        <div className="overflow-x-auto">
          <table
            aria-label={`${query.title} diagnostic rows`}
            className="w-full min-w-[30rem] border-collapse text-left"
          >
            <thead className="bg-ink-900/80">
              <tr className="border-b border-line/50 font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
                {result.columns.map((column) => (
                  <th key={column} scope="col" className="px-3 py-2 font-medium">
                    {column.replaceAll("_", " ")}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-line/40">
              {result.rows.length === 0 ? (
                <tr>
                  <td
                    colSpan={Math.max(result.columns.length, 1)}
                    className="px-3 py-3 text-xs text-mist-500"
                  >
                    No rows returned.
                  </td>
                </tr>
              ) : (
                result.rows.map((row, rowIndex) => (
                  <tr
                    key={`${query.template_code}-${String(rowIndex)}`}
                    className="hover:bg-ink-850/40"
                  >
                    {result.columns.map((column) => (
                      <td
                        key={column}
                        className="px-3 py-2 font-mono text-[10px] text-mist-200"
                      >
                        {formatCellValue(row[column])}
                      </td>
                    ))}
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="px-3 py-3 text-xs leading-relaxed text-mist-400">
          {query.error ?? `Diagnostic ${query.status}; no rows are available.`}
        </p>
      )}
    </article>
  );
}

function LogsPanel({
  logs,
  isPending,
  isError,
  error,
  onRetry,
}: {
  readonly logs: readonly IncidentLog[];
  readonly isPending: boolean;
  readonly isError: boolean;
  readonly error: unknown;
  readonly onRetry: () => void;
}): ReactElement {
  return (
    <section aria-labelledby="logs-heading" className="panel overflow-hidden">
      <div className="flex flex-wrap items-end justify-between gap-3 border-b border-line/60 px-4 py-4 sm:px-5">
        <div>
          <p className="eyebrow">Correlated timeline</p>
          <h2
            id="logs-heading"
            className="mt-1 text-lg font-medium text-mist-50"
          >
            Structured logs
          </h2>
        </div>
        <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
          correlation-scoped JSON
        </p>
      </div>

      <div aria-busy={isPending}>
        {isPending ? (
          <div aria-hidden="true" className="space-y-4 p-4 sm:p-5">
            {Array.from({ length: 4 }, (_, index) => (
              <div key={index} className="animate-pulse space-y-2">
                <div className="h-2 w-44 rounded bg-ink-800" />
                <div className="h-3 w-3/4 rounded bg-ink-800" />
                <div className="h-2 w-1/2 rounded bg-ink-800/80" />
              </div>
            ))}
          </div>
        ) : isError ? (
          <QueryError
            className="m-4 sm:m-5"
            title="Correlated logs unavailable"
            error={error}
            onRetry={onRetry}
          />
        ) : (
          <LogViewer logs={logs} />
        )}
      </div>
    </section>
  );
}

function BlastRadiusCard({
  blastRadius,
}: {
  readonly blastRadius: BlastRadius | undefined;
}): ReactElement {
  return (
    <section
      aria-labelledby="blast-radius-heading"
      className="panel overflow-hidden"
    >
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line/60 px-4 py-4 sm:px-5">
        <div>
          <p className="eyebrow">Impact envelope</p>
          <h2
            id="blast-radius-heading"
            className="mt-1 text-lg font-medium text-mist-50"
          >
            Blast radius
          </h2>
        </div>
        {blastRadius === undefined ? (
          <span className="rounded-full border border-line/70 bg-ink-850 px-2.5 py-1 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
            Awaiting triage
          </span>
        ) : (
          <span
            className={cn(
              "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono text-[9px] uppercase tracking-[0.14em]",
              blastRadius.sla_breach_imminent
                ? "border-danger/35 bg-danger/[0.08] text-danger"
                : "border-mint/25 bg-mint/[0.06] text-mint",
            )}
          >
            {blastRadius.sla_breach_imminent ? (
              <ShieldAlert aria-hidden="true" className="size-3" />
            ) : (
              <ShieldCheck aria-hidden="true" className="size-3" />
            )}
            {blastRadius.sla_breach_imminent
              ? "SLA breach imminent"
              : "SLA contained"}
          </span>
        )}
      </div>

      {blastRadius === undefined ? (
        <div className="flex items-start gap-3 p-4 sm:p-5">
          <Radar
            aria-hidden="true"
            className="mt-0.5 size-4 shrink-0 text-mist-500"
          />
          <p className="text-xs leading-relaxed text-mist-400">
            Deterministic diagnostics calculate affected orders, warehouses,
            SKUs, and units before any remediation is proposed.
          </p>
        </div>
      ) : (
        <div className="space-y-4 p-4 sm:p-5">
          <dl className="grid grid-cols-2 gap-2">
            <div className="rounded-lg border border-line/60 bg-ink-950/40 p-3">
              <dt className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
                Impacted units
              </dt>
              <dd className="mt-1 font-mono text-2xl tabular-nums text-mist-50">
                {formatQuantity(blastRadius.impacted_units)}
              </dd>
            </div>
            <div className="rounded-lg border border-line/60 bg-ink-950/40 p-3">
              <dt className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
                Affected orders
              </dt>
              <dd className="mt-1 font-mono text-2xl tabular-nums text-mist-50">
                {formatQuantity(blastRadius.affected_order_ids.length)}
              </dd>
            </div>
          </dl>

          <BlastList
            label="Orders"
            values={blastRadius.affected_order_ids}
            emptyCopy="No orders in the impact envelope."
          />
          <BlastList
            label="Warehouses"
            values={blastRadius.affected_warehouses}
            emptyCopy="No warehouse scope recorded."
          />
          <BlastList
            label="SKUs"
            values={blastRadius.affected_skus}
            emptyCopy="No SKU scope recorded."
          />
        </div>
      )}
    </section>
  );
}

function BlastList({
  label,
  values,
  emptyCopy,
}: {
  readonly label: string;
  readonly values: readonly string[];
  readonly emptyCopy: string;
}): ReactElement {
  return (
    <div>
      <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
        {label}
      </p>
      {values.length === 0 ? (
        <p className="mt-1 text-[11px] text-mist-500">{emptyCopy}</p>
      ) : (
        <ul className="mt-1.5 flex flex-wrap gap-1.5">
          {values.map((value) => (
            <li
              key={value}
              className="rounded border border-line/70 bg-ink-850 px-1.5 py-0.5 font-mono text-[10px] text-mist-200"
            >
              {value}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function TriagePlanCard({
  triage,
}: {
  readonly triage: TriageRun | undefined;
}): ReactElement {
  const plan = triage?.triage_plan;
  const confidencePercent =
    plan === undefined ? 0 : Math.round(plan.confidence_score * 100);

  return (
    <section
      aria-labelledby="triage-plan-heading"
      className="panel overflow-hidden"
    >
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line/60 px-4 py-4 sm:px-5">
        <div>
          <p className="eyebrow">Decision support</p>
          <h2
            id="triage-plan-heading"
            className="mt-1 text-lg font-medium text-mist-50"
          >
            Triage plan
          </h2>
        </div>
        <Sparkles aria-hidden="true" className="size-4 text-signal" />
      </div>

      {triage === undefined || plan === undefined ? (
        <p className="p-4 text-xs leading-relaxed text-mist-400 sm:p-5">
          The root cause, contributing factors, typed remediation, rollback
          strategy, and critic notes appear after a successful triage run.
        </p>
      ) : (
        <div className="space-y-4 p-4 sm:p-5">
          <div>
            <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
              Root cause
            </p>
            <p className="mt-1 text-sm leading-relaxed text-mist-100">
              {plan.root_cause}
            </p>
          </div>

          <div>
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
                <Gauge aria-hidden="true" className="size-3" />
                Confidence
              </span>
              <span className="font-mono text-[10px] tabular-nums text-mist-200">
                {String(confidencePercent)}%
              </span>
            </div>
            <div
              role="meter"
              aria-label="Triage confidence"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={confidencePercent}
              className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-ink-800"
            >
              <span
                className={cn(
                  "block h-full rounded-full",
                  confidencePercent >= 70
                    ? "bg-mint"
                    : confidencePercent >= 40
                      ? "bg-signal"
                      : "bg-danger",
                )}
                style={{ width: `${String(confidencePercent)}%` }}
              />
            </div>
          </div>

          {plan.contributing_factors.length > 0 ? (
            <div>
              <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
                Contributing factors
              </p>
              <ul className="mt-1.5 space-y-1.5">
                {plan.contributing_factors.map((factor) => (
                  <li
                    key={factor}
                    className="flex gap-2 text-xs leading-relaxed text-mist-300"
                  >
                    <span
                      aria-hidden="true"
                      className="mt-1.5 size-1 shrink-0 rounded-full bg-signal"
                    />
                    {factor}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          <div className="rounded-lg border border-signal/25 bg-signal/[0.045] p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-signal">
                Proposed remediation
              </p>
              <span className="rounded border border-signal/30 bg-ink-950/50 px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-[0.1em] text-signal">
                {plan.remediation.action_type}
              </span>
            </div>
            <p className="mt-2 text-xs leading-relaxed text-mist-200">
              {plan.remediation.explanation}
            </p>
            <p className="mt-2 font-mono text-[10px] text-mist-400">
              {ACTION_LABELS[plan.remediation.action_type] ??
                plan.remediation.action_type}
            </p>

            <p className="mt-3 font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
              Target IDs
            </p>
            <ul className="mt-1 flex flex-wrap gap-1.5">
              {plan.remediation.target_ids.map((targetId) => (
                <li
                  key={targetId}
                  className="break-all rounded border border-line/70 bg-ink-950/50 px-1.5 py-0.5 font-mono text-[10px] text-mist-200"
                >
                  {targetId}
                </li>
              ))}
            </ul>

            {Object.keys(plan.remediation.parameters).length > 0 ? (
              <>
                <p className="mt-3 font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
                  Parameters
                </p>
                <dl className="mt-1 space-y-1">
                  {Object.entries(plan.remediation.parameters).map(
                    ([key, value]) => (
                      <div
                        key={key}
                        className="flex flex-wrap items-baseline justify-between gap-2 border-b border-line/40 pb-1 last:border-0 last:pb-0"
                      >
                        <dt className="font-mono text-[10px] text-mist-400">
                          {key}
                        </dt>
                        <dd className="break-all font-mono text-[10px] text-mist-200">
                          {formatParameterValue(value)}
                        </dd>
                      </div>
                    ),
                  )}
                </dl>
              </>
            ) : null}
          </div>

          <div>
            <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
              Rollback strategy
            </p>
            <p className="mt-1 text-xs leading-relaxed text-mist-300">
              {plan.remediation.rollback_strategy}
            </p>
          </div>

          <div
            className={cn(
              "rounded-lg border p-3",
              triage.critic_status === "APPROVED_FOR_DRYRUN"
                ? "border-mint/25 bg-mint/[0.04]"
                : "border-danger/30 bg-danger/[0.06]",
            )}
          >
            <div className="flex items-center gap-1.5">
              {triage.critic_status === "APPROVED_FOR_DRYRUN" ? (
                <ShieldCheck aria-hidden="true" className="size-3.5 text-mint" />
              ) : (
                <ShieldAlert
                  aria-hidden="true"
                  className="size-3.5 text-danger"
                />
              )}
              <p
                className={cn(
                  "font-mono text-[9px] uppercase tracking-[0.14em]",
                  triage.critic_status === "APPROVED_FOR_DRYRUN"
                    ? "text-mint"
                    : "text-danger",
                )}
              >
                Safety critic / {triage.critic_status}
              </p>
            </div>
            <p className="mt-1.5 text-xs leading-relaxed text-mist-300">
              {triage.critic_notes}
            </p>
          </div>
        </div>
      )}
    </section>
  );
}

function SopAccordion({
  runbooks,
  citedCodes,
  available,
}: {
  readonly runbooks: readonly RunbookSearchResult[];
  readonly citedCodes: readonly string[];
  readonly available: boolean;
}): ReactElement {
  return (
    <section aria-labelledby="sop-heading" className="panel overflow-hidden">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line/60 px-4 py-4 sm:px-5">
        <div>
          <p className="eyebrow">Knowledge retrieval</p>
          <h2
            id="sop-heading"
            className="mt-1 text-lg font-medium text-mist-50"
          >
            Cited SOPs
          </h2>
        </div>
        <span className="inline-flex items-center gap-1.5 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
          <BookOpenCheck aria-hidden="true" className="size-3.5" />
          {available ? `${String(runbooks.length)} retrieved` : "Awaiting triage"}
        </span>
      </div>

      {!available ? (
        <p className="p-4 text-xs leading-relaxed text-mist-400 sm:p-5">
          Hybrid keyword and local-embedding retrieval cites the SOPs used to
          ground the plan. Expand a row to read the exact source Markdown.
        </p>
      ) : runbooks.length === 0 ? (
        <p className="p-4 text-xs text-mist-400 sm:p-5">
          No SOP matched the incident evidence. The plan fell back to its
          explicit manual-escalation guidance.
        </p>
      ) : (
        <div className="divide-y divide-line/50">
          {runbooks.map((runbook) => {
            const isCited = citedCodes.includes(runbook.runbook_code);

            return (
              <details key={runbook.runbook_code} className="group">
                <summary className="flex cursor-pointer select-none flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3 transition-colors hover:bg-ink-850/50 sm:px-5">
                  <ChevronDown
                    aria-hidden="true"
                    className="size-3.5 shrink-0 text-mist-500 transition-transform group-open:rotate-180"
                  />
                  <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-signal">
                    {runbook.runbook_code}
                  </span>
                  <span className="min-w-0 flex-1 truncate text-xs font-medium text-mist-200">
                    {runbook.title}
                  </span>
                  {isCited ? (
                    <span className="rounded border border-mint/25 bg-mint/[0.06] px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-[0.12em] text-mint">
                      Cited
                    </span>
                  ) : null}
                  <span className="font-mono text-[9px] uppercase tracking-[0.12em] tabular-nums text-mist-500">
                    {(runbook.score * 100).toFixed(0)}% match
                  </span>
                </summary>
                <div className="border-t border-line/50 bg-ink-950/40 px-4 py-3 sm:px-5">
                  <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-mist-300">
                    {runbook.content_markdown}
                  </pre>
                </div>
              </details>
            );
          })}
        </div>
      )}
    </section>
  );
}

function BackLink(): ReactElement {
  return (
    <Link
      to="/"
      className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.16em] text-mist-500 transition-colors hover:text-signal"
    >
      <ArrowLeft aria-hidden="true" className="size-3.5" />
      Control Tower
    </Link>
  );
}

function TriageSkeleton(): ReactElement {
  return (
    <div aria-busy="true" className="space-y-6">
      <div className="space-y-3">
        <BackLink />
        <div className="h-3 w-40 animate-pulse rounded bg-ink-800" />
        <div className="h-8 w-2/3 animate-pulse rounded bg-ink-800" />
        <div className="h-3 w-1/2 animate-pulse rounded bg-ink-800/80" />
      </div>
      <div className="grid gap-6 xl:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
        <div className="space-y-6">
          <div className="panel h-48 animate-pulse" />
          <div className="panel h-64 animate-pulse" />
          <div className="panel h-72 animate-pulse" />
        </div>
        <div className="space-y-6">
          <div className="panel h-56 animate-pulse" />
          <div className="panel h-72 animate-pulse" />
          <div className="panel h-64 animate-pulse" />
        </div>
      </div>
      <p className="sr-only">Loading incident evidence</p>
    </div>
  );
}

function IncidentHeader({
  incident,
  onOpenRca,
}: {
  readonly incident: IncidentDetail;
  readonly onOpenRca: () => void;
}): ReactElement {
  return (
    <header className="border-b border-line/70 pb-5">
      <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.16em] text-mist-500">
        <BackLink />
        <span aria-hidden="true" className="text-line">
          /
        </span>
        <span>{incident.incident_key}</span>
        <span aria-hidden="true" className="text-line">
          /
        </span>
        <span>{incident.scenario_code ?? "MANUAL"}</span>
      </div>

      <div className="mt-4 flex flex-col gap-4 xl:flex-row xl:items-start xl:justify-between">
        <div className="min-w-0 max-w-4xl">
          <div className="flex flex-wrap items-center gap-2">
            <span
              className={cn(
                "inline-flex items-center rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold tracking-[0.08em]",
                SEVERITY_STYLES[incident.severity],
              )}
            >
              {incident.severity}
            </span>
            <span
              className={cn(
                "inline-flex items-center rounded-full border px-2 py-0.5 font-mono text-[9px] uppercase tracking-[0.14em]",
                STATUS_STYLES[incident.status],
              )}
            >
              {incident.status.replaceAll("_", " ")}
            </span>
            <span className="rounded border border-line/70 bg-ink-850 px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-[0.12em] text-mist-400">
              {incident.error_code}
            </span>
          </div>

          <h1 className="mt-2 text-balance text-2xl font-semibold tracking-tight text-mist-50 sm:text-3xl">
            {incident.title}
          </h1>
          <p className="mt-2 max-w-3xl text-sm leading-relaxed text-mist-400">
            {incident.description}
          </p>

          <dl className="mt-3 flex flex-wrap gap-x-5 gap-y-2 font-mono text-[10px] uppercase tracking-[0.1em] text-mist-500">
            <div className="inline-flex items-center gap-1.5">
              <dt>Created</dt>
              <dd className="text-mist-300">
                {formatUtcDateTime(incident.created_at)}
              </dd>
            </div>
            <div className="inline-flex items-center gap-1.5">
              <dt>SLA due</dt>
              <dd className="text-mist-300">
                {formatUtcDateTime(incident.sla_due_at)}
              </dd>
            </div>
            <div className="inline-flex items-center gap-1.5">
              <dt>Correlation</dt>
              <dd className="break-all normal-case tracking-normal text-mist-300">
                {incident.correlation_id}
              </dd>
            </div>
          </dl>
        </div>

        <button
          type="button"
          onClick={onOpenRca}
          className="inline-flex shrink-0 items-center justify-center gap-2 rounded-lg border border-line/80 bg-ink-900 px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-200 transition-colors hover:border-signal/40 hover:text-signal"
        >
          <FileText aria-hidden="true" className="size-3.5" />
          Export RCA
        </button>
      </div>
    </header>
  );
}

/** Split-pane incident workspace for triage evidence and guarded remediation. */
export function TriageConsole(): ReactElement {
  const { id } = useParams<{ id: string }>();
  const incidentId = id ?? "";
  const queryClient = useQueryClient();
  const [rcaOpen, setRcaOpen] = useState(false);

  const incidentQuery = useQuery({
    queryKey: ["incident", incidentId],
    queryFn: () => apiClient.getIncident(incidentId, { limit: 100 }),
    enabled: incidentId.length > 0,
  });
  const logsQuery = useQuery({
    queryKey: ["incident-logs", incidentId],
    queryFn: () => apiClient.listIncidentLogs(incidentId, { limit: 100 }),
    enabled: incidentId.length > 0,
  });

  const dryRunMutation = useMutation({
    mutationFn: () => apiClient.dryRunIncident(incidentId),
  });

  const applyMutation = useMutation({
    mutationFn: (operatorNote: string) => {
      const approvalToken = dryRunMutation.data?.approval_token;
      if (approvalToken === undefined) {
        throw new Error(
          "No approval token is available. Run a dry-run before applying a patch.",
        );
      }
      return apiClient.applyPatch(incidentId, {
        approval_token: approvalToken,
        operator_note: operatorNote.length > 0 ? operatorNote : undefined,
      });
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({
        queryKey: ["incident", incidentId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["incident-logs", incidentId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["incident-rca", incidentId],
      });
    },
  });

  const triageMutation = useMutation({
    mutationFn: () => apiClient.runTriage(incidentId),
    onSuccess: () => {
      dryRunMutation.reset();
      applyMutation.reset();
      void queryClient.invalidateQueries({
        queryKey: ["incident", incidentId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["incident-rca", incidentId],
      });
    },
  });

  if (id === undefined) {
    return (
      <div className="space-y-4">
        <BackLink />
        <div className="panel p-6 text-sm text-mist-400">
          No incident was selected. Open an incident from the Control Tower.
        </div>
      </div>
    );
  }

  if (incidentQuery.isPending) {
    return <TriageSkeleton />;
  }

  if (incidentQuery.isError) {
    return (
      <div className="space-y-4">
        <BackLink />
        <QueryError
          title="Incident unavailable"
          error={incidentQuery.error}
          onRetry={() => {
            void incidentQuery.refetch();
          }}
        />
      </div>
    );
  }

  const incident = incidentQuery.data;
  const triage = triageMutation.data;
  const logs = logsQuery.data ?? [];
  const runbooks = triage?.retrieved_runbooks ?? [];
  const citedCodes = triage?.triage_plan.cited_runbook_codes ?? [];

  const dryRunBlocker = (() => {
    if (triageMutation.isPending) {
      return "Wait for the five-node triage to finish before previewing a patch.";
    }
    if (incident.status === "RESOLVED") {
      return "The incident is resolved; no further patch can be applied.";
    }
    if (triage === undefined) {
      return "Run triage to produce a schema-locked remediation plan before requesting a dry-run.";
    }
    if (triage.critic_status !== "APPROVED_FOR_DRYRUN") {
      return "The deterministic safety critic blocked this plan. No write may be previewed or applied.";
    }
    if (triage.triage_plan.remediation.action_type === "MANUAL_ESCALATION_ONLY") {
      return "This plan requires manual escalation; no automated patch is available.";
    }
    return null;
  })();

  function requestDryRun(): void {
    dryRunMutation.reset();
    dryRunMutation.mutate();
  }

  return (
    <div className="space-y-5">
      <IncidentHeader
        incident={incident}
        onOpenRca={() => {
          setRcaOpen(true);
        }}
      />

      <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
        <div className="min-w-0 space-y-6">
          <PipelinePanel
            incident={incident}
            triage={triage}
            trace={triage?.trace ?? []}
            isRunning={triageMutation.isPending}
            isError={triageMutation.isError}
            error={triageMutation.error}
            onRunTriage={() => {
              triageMutation.mutate();
            }}
          />

          <DiagnosticsPanel triage={triage} />

          <LogsPanel
            logs={logs}
            isPending={logsQuery.isPending}
            isError={logsQuery.isError}
            error={logsQuery.error}
            onRetry={() => {
              void logsQuery.refetch();
            }}
          />
        </div>

        <div className="min-w-0 space-y-6">
          <BlastRadiusCard blastRadius={triage?.blast_radius} />

          <TriagePlanCard triage={triage} />

          <SopAccordion
            runbooks={runbooks}
            citedCodes={citedCodes}
            available={triage !== undefined}
          />

          <div className="space-y-3">
            <DryRunDiffViewer
              dryRun={dryRunMutation.data ?? null}
              dryRunBlocker={dryRunBlocker}
              isDryRunning={dryRunMutation.isPending}
              onRequestDryRun={requestDryRun}
              onApply={(operatorNote) => {
                applyMutation.mutate(operatorNote);
              }}
              isApplying={applyMutation.isPending}
              applyResult={applyMutation.data ?? null}
              incidentStatus={incident.status}
            />

            {dryRunMutation.isError ? (
              <QueryError
                title="Dry-run preview failed"
                error={dryRunMutation.error}
                onRetry={requestDryRun}
                retryLabel="Retry dry-run"
              />
            ) : null}

            {applyMutation.isError ? (
              <QueryError
                title="Patch apply failed"
                error={applyMutation.error}
              />
            ) : null}
          </div>

          <p className="flex items-start gap-2 rounded-xl border border-dashed border-line/70 px-3 py-2.5 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
            <LockKeyhole
              aria-hidden="true"
              className="mt-0.5 size-3.5 shrink-0 text-mint"
            />
            Read-only evidence, schema-locked plan, human approval before any
            write.
          </p>
        </div>
      </div>

      <RcaDrawer
        open={rcaOpen}
        incidentId={incident.id}
        incidentKey={incident.incident_key}
        onClose={() => {
          setRcaOpen(false);
        }}
      />
    </div>
  );
}
