import {
  CheckCircle2,
  Clock3,
  FileDiff,
  Loader2,
  LockKeyhole,
  Play,
  ShieldCheck,
  TriangleAlert,
} from "lucide-react";
import { useEffect, useMemo, useState, type ReactElement } from "react";

import { cn } from "@/lib/cn";
import { formatDuration, formatUtcDateTime } from "@/lib/format";
import type {
  DryRunResponse,
  IncidentStatus,
  JsonObject,
  JsonValue,
  PatchApplyResponse,
} from "@/types/api";

export interface DryRunDiffRow {
  readonly path: string;
  readonly before: string;
  readonly after: string;
  readonly changed: boolean;
}

function formatLeaf(value: JsonValue): string {
  if (value === null) {
    return "null";
  }
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  return JSON.stringify(value);
}

function flattenSnapshot(
  value: JsonValue,
  path: string,
  target: Map<string, string>,
): void {
  if (value === null || typeof value !== "object") {
    target.set(path.length > 0 ? path : "(root)", formatLeaf(value));
    return;
  }

  if (Array.isArray(value)) {
    if (value.length === 0) {
      target.set(path.length > 0 ? path : "(root)", "[]");
      return;
    }
    value.forEach((item, index) => {
      flattenSnapshot(item, `${path}[${index}]`, target);
    });
    return;
  }

  const entries = Object.entries(value);
  if (entries.length === 0) {
    target.set(path.length > 0 ? path : "(root)", "{}");
    return;
  }

  for (const [key, child] of entries) {
    flattenSnapshot(child, path.length > 0 ? `${path}.${key}` : key, target);
  }
}

/** Flatten two JSON snapshots into a stable path-oriented before/after diff. */
export function buildDryRunDiff(
  before: JsonObject,
  after: JsonObject,
): readonly DryRunDiffRow[] {
  const beforeValues = new Map<string, string>();
  const afterValues = new Map<string, string>();
  flattenSnapshot(before, "", beforeValues);
  flattenSnapshot(after, "", afterValues);

  const paths = new Set([...beforeValues.keys(), ...afterValues.keys()]);
  return [...paths].map((path) => {
    const beforeValue = beforeValues.get(path);
    const afterValue = afterValues.get(path);
    return {
      path,
      before: beforeValue ?? "—",
      after: afterValue ?? "—",
      changed: beforeValue !== afterValue,
    };
  });
}

function useNow(enabled: boolean): number {
  const [now, setNow] = useState<number>(() => Date.now());

  useEffect(() => {
    if (!enabled) {
      return;
    }
    setNow(Date.now());
    const timer = window.setInterval(() => {
      setNow(Date.now());
    }, 1_000);
    return () => {
      window.clearInterval(timer);
    };
  }, [enabled]);

  return now;
}

interface DryRunDiffViewerProps {
  readonly dryRun: DryRunResponse | null;
  readonly dryRunBlocker: string | null;
  readonly isDryRunning: boolean;
  readonly onRequestDryRun: () => void;
  readonly onApply: (operatorNote: string) => void;
  readonly isApplying: boolean;
  readonly applyResult: PatchApplyResponse | null;
  readonly incidentStatus: IncidentStatus;
}

/** Rolled-back before/after preview plus the guarded approval control. */
export function DryRunDiffViewer({
  dryRun,
  dryRunBlocker,
  isDryRunning,
  onRequestDryRun,
  onApply,
  isApplying,
  applyResult,
  incidentStatus,
}: DryRunDiffViewerProps): ReactElement {
  const [operatorNote, setOperatorNote] = useState("");
  const now = useNow(dryRun !== null && applyResult === null);

  const diffRows = useMemo(
    () =>
      dryRun === null
        ? []
        : buildDryRunDiff(dryRun.before_snapshot, dryRun.after_snapshot),
    [dryRun],
  );
  const changedRows = diffRows.filter((row) => row.changed).length;

  if (applyResult !== null) {
    return (
      <section
        role="status"
        aria-labelledby="patch-applied-heading"
        className="rounded-xl border border-mint/30 bg-mint/[0.06] p-5"
      >
        <div className="flex items-start gap-3">
          <span className="grid size-9 shrink-0 place-items-center rounded-lg border border-mint/30 bg-mint/[0.08]">
            <CheckCircle2 aria-hidden="true" className="size-4 text-mint" />
          </span>
          <div className="min-w-0">
            <h2
              id="patch-applied-heading"
              className="font-mono text-[10px] uppercase tracking-[0.18em] text-mint"
            >
              Patch applied
            </h2>
            <p className="mt-1 text-sm leading-relaxed text-mist-200">
              Incident status is{" "}
              <span className="font-mono text-mint">RESOLVED</span>. The audit
              history retains the signed approval and after-snapshot.
            </p>
            <p className="mt-2 break-all font-mono text-[10px] uppercase tracking-[0.12em] text-mist-500">
              Audit {applyResult.audit_id}
            </p>
          </div>
        </div>
      </section>
    );
  }

  if (dryRun === null) {
    const requestBlocked = dryRunBlocker !== null;

    return (
      <section
        aria-labelledby="dry-run-heading"
        className="panel overflow-hidden"
      >
        <div className="border-b border-line/60 px-4 py-4 sm:px-5">
          <p className="eyebrow">Safe patch</p>
          <h2
            id="dry-run-heading"
            className="mt-1 text-lg font-medium text-mist-50"
          >
            Dry-run &amp; approval
          </h2>
        </div>
        <div className="p-4 sm:p-5">
          <div className="flex items-start gap-3">
            <span className="grid size-9 shrink-0 place-items-center rounded-lg border border-signal/25 bg-signal/[0.06] text-signal">
              <FileDiff aria-hidden="true" className="size-4" />
            </span>
            <div className="min-w-0">
              <p className="text-sm font-medium text-mist-100">
                No rolled-back preview yet
              </p>
              <p className="mt-1 text-xs leading-relaxed text-mist-400">
                A dry-run executes the typed remediation inside a savepoint,
                captures the exact before and after rows, then rolls everything
                back. No changes are committed until a human approves.
              </p>
            </div>
          </div>

          {dryRunBlocker === null ? null : (
            <div className="mt-4 flex items-start gap-2 rounded-lg border border-signal/25 bg-signal/[0.05] px-3 py-2.5">
              <LockKeyhole
                aria-hidden="true"
                className="mt-0.5 size-3.5 shrink-0 text-signal"
              />
              <p className="text-xs leading-relaxed text-signal/90">
                {dryRunBlocker}
              </p>
            </div>
          )}

          <div className="mt-4 flex flex-wrap items-center gap-3">
            <button
              type="button"
              onClick={onRequestDryRun}
              disabled={requestBlocked || isDryRunning}
              className="inline-flex items-center gap-2 rounded-lg border border-signal/30 bg-signal/[0.08] px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-signal transition-colors hover:border-signal/60 hover:bg-signal/[0.12] disabled:cursor-not-allowed disabled:opacity-50"
            >
              {isDryRunning ? (
                <Loader2 aria-hidden="true" className="size-3.5 animate-spin" />
              ) : (
                <Play aria-hidden="true" className="size-3.5" />
              )}
              {isDryRunning ? "Running dry-run" : "Run dry-run"}
            </button>
            <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
              HMAC approval token · 10 minute TTL
            </p>
          </div>

          <button
            type="button"
            disabled
            className="mt-3 inline-flex w-full cursor-not-allowed items-center justify-center gap-2 rounded-lg border border-mint/20 bg-ink-950/40 px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-mint/50 opacity-50"
          >
            <ShieldCheck aria-hidden="true" className="size-3.5" />
            Approve &amp; Apply Patch
          </button>
          <p className="mt-2 text-center font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
            Locked until a rolled-back dry-run returns a valid approval token
          </p>
        </div>
      </section>
    );
  }

  const expiresAtMs = Date.parse(dryRun.expires_at);
  const invalidExpiry = Number.isNaN(expiresAtMs);
  const tokenExpired = invalidExpiry || now >= expiresAtMs;
  const remainingSeconds = invalidExpiry
    ? 0
    : Math.max(0, Math.ceil((expiresAtMs - now) / 1_000));
  const canApply =
    incidentStatus !== "RESOLVED" && !tokenExpired && !isApplying;
  const applyBlockedReason =
    incidentStatus === "RESOLVED"
      ? "The incident is already resolved."
      : tokenExpired
        ? "The approval token expired. Run a fresh dry-run to mint a new token."
        : null;

  return (
    <section aria-labelledby="dry-run-heading" className="panel overflow-hidden">
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line/60 px-4 py-4 sm:px-5">
        <div>
          <p className="eyebrow">Safe patch</p>
          <h2
            id="dry-run-heading"
            className="mt-1 text-lg font-medium text-mist-50"
          >
            Dry-run preview
          </h2>
        </div>
        <span
          className={cn(
            "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono text-[9px] uppercase tracking-[0.14em]",
            tokenExpired
              ? "border-danger/40 bg-danger/[0.08] text-danger"
              : "border-mint/25 bg-mint/[0.06] text-mint",
          )}
        >
          {tokenExpired ? (
            <TriangleAlert aria-hidden="true" className="size-3" />
          ) : (
            <Clock3 aria-hidden="true" className="size-3" />
          )}
          {tokenExpired
            ? "Approval expired"
            : `${formatDuration(remainingSeconds)} token TTL`}
        </span>
      </div>

      <div className="space-y-4 p-4 sm:p-5">
        <dl className="grid gap-3 sm:grid-cols-3">
          <div className="rounded-lg border border-line/60 bg-ink-950/40 p-3">
            <dt className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
              Rows affected
            </dt>
            <dd className="mt-1 font-mono text-lg tabular-nums text-mist-50">
              {dryRun.rows_affected}
            </dd>
          </div>
          <div className="rounded-lg border border-line/60 bg-ink-950/40 p-3">
            <dt className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
              Expires
            </dt>
            <dd className="mt-1 text-[11px] text-mist-200">
              {formatUtcDateTime(dryRun.expires_at)}
            </dd>
          </div>
          <div className="rounded-lg border border-line/60 bg-ink-950/40 p-3">
            <dt className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
              Snapshot
            </dt>
            <dd className="mt-1 font-mono text-[10px] uppercase tracking-[0.1em] text-mint">
              Rolled back
            </dd>
          </div>
        </dl>

        <div>
          <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
            {dryRun.action_type}
          </p>
          <p className="mt-1 break-words text-xs leading-relaxed text-mist-300">
            {dryRun.sql_summary}
          </p>
        </div>

        <div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="font-mono text-[10px] uppercase tracking-[0.16em] text-mist-200">
              Before / after diff
            </h3>
            <p className="font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
              {changedRows} changed of {diffRows.length} fields
            </p>
          </div>

          {diffRows.length === 0 ? (
            <p className="mt-3 rounded-lg border border-line/60 bg-ink-950/40 px-3 py-4 text-xs text-mist-400">
              The snapshots contain no scalar leaves to compare.
            </p>
          ) : (
            <div className="mt-2 max-h-[22rem] overflow-auto rounded-lg border border-line/60">
              <table
                aria-label="Dry-run before and after diff"
                className="w-full min-w-[34rem] border-collapse text-left"
              >
                <caption className="sr-only">
                  Before and after values for the rolled-back remediation
                  preview
                </caption>
                <thead className="sticky top-0 bg-ink-900">
                  <tr className="border-b border-line/60 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
                    <th scope="col" className="px-3 py-2 font-medium">
                      Path
                    </th>
                    <th scope="col" className="px-3 py-2 font-medium">
                      Before
                    </th>
                    <th scope="col" className="px-3 py-2 font-medium">
                      After
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line/40">
                  {diffRows.map((row) => (
                    <tr
                      key={row.path}
                      data-changed={row.changed ? "true" : "false"}
                      className={cn(
                        row.changed
                          ? "bg-signal/[0.045]"
                          : "bg-transparent opacity-75",
                      )}
                    >
                      <td className="px-3 py-2 font-mono text-[10px] text-mist-400">
                        <span className="break-all">{row.path}</span>
                      </td>
                      <td className="px-3 py-2 font-mono text-[10px] text-danger/90">
                        <span className="break-all">{row.before}</span>
                      </td>
                      <td className="px-3 py-2 font-mono text-[10px] text-mint">
                        <span className="break-all">{row.after}</span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <form
          onSubmit={(event) => {
            event.preventDefault();
            onApply(operatorNote.trim());
          }}
          className="rounded-lg border border-line/60 bg-ink-950/40 p-3"
        >
          <div className="flex items-center gap-2">
            <ShieldCheck aria-hidden="true" className="size-3.5 text-mint" />
            <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-mint">
              Human approval gate
            </p>
          </div>
          <label
            htmlFor="operator-note"
            className="mt-3 block font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500"
          >
            Operator note (optional)
          </label>
          <textarea
            id="operator-note"
            value={operatorNote}
            onChange={(event) => {
              setOperatorNote(event.target.value);
            }}
            maxLength={2_000}
            rows={2}
            placeholder="Why is this patch safe to apply now?"
            className="mt-1 w-full resize-y rounded-lg border border-line/80 bg-ink-950/70 px-3 py-2 text-xs text-mist-200 placeholder:text-mist-500 focus:border-signal/50 focus:outline-none"
          />

          {applyBlockedReason === null ? null : (
            <p className="mt-2 text-xs leading-relaxed text-signal">
              {applyBlockedReason}
            </p>
          )}

          <button
            type="submit"
            disabled={!canApply}
            className="mt-3 inline-flex w-full items-center justify-center gap-2 rounded-lg border border-mint/30 bg-mint/[0.08] px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-mint transition-colors hover:border-mint/60 hover:bg-mint/[0.12] disabled:cursor-not-allowed disabled:opacity-40"
          >
            {isApplying ? (
              <Loader2 aria-hidden="true" className="size-3.5 animate-spin" />
            ) : (
              <ShieldCheck aria-hidden="true" className="size-3.5" />
            )}
            {isApplying ? "Applying patch" : "Approve & Apply Patch"}
          </button>
          <p className="mt-2 text-center font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
            Commits atomically · writes immutable audit log
          </p>
        </form>
      </div>
    </section>
  );
}
