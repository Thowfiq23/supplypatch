import { useQuery } from "@tanstack/react-query";
import {
  BookLock,
  ChevronRight,
  Clock3,
  Database,
  FileClock,
  Fingerprint,
  History,
  RefreshCw,
  ScrollText,
  ShieldCheck,
  TriangleAlert,
} from "lucide-react";
import { useMemo, useState, type ReactElement } from "react";

import { apiClient } from "@/api/client";
import {
  buildDryRunDiff,
  type DryRunDiffRow,
} from "@/components/DryRunDiffViewer";
import { QueryError } from "@/components/QueryError";
import { cn } from "@/lib/cn";
import { formatUtcDateTime } from "@/lib/format";
import type { JsonObject, PatchAuditLog } from "@/types/api";

const AUDIT_QUERY_KEY = ["audit-logs"] as const;

function matchesSearch(entry: PatchAuditLog, needle: string): boolean {
  if (needle.length === 0) {
    return true;
  }
  const haystack = [
    entry.incident_key,
    entry.action_type,
    entry.executed_sql_summary,
    entry.operator_note,
  ]
    .join(" ")
    .toLowerCase();
  return haystack.includes(needle);
}

function AuditSkeleton(): ReactElement {
  return (
    <div aria-hidden="true" className="animate-pulse space-y-2 p-3">
      {[0, 1, 2].map((index) => (
        <div
          key={index}
          className="rounded-lg border border-line/60 bg-ink-950/40 p-3"
        >
          <div className="h-2 w-1/4 rounded bg-ink-800" />
          <div className="mt-2 h-2 w-3/5 rounded bg-ink-800/80" />
          <div className="mt-2 h-2 w-2/5 rounded bg-ink-800/80" />
        </div>
      ))}
    </div>
  );
}

function AuditListItem({
  entry,
  selected,
  onSelect,
}: {
  readonly entry: PatchAuditLog;
  readonly selected: boolean;
  readonly onSelect: (id: string) => void;
}): ReactElement {
  return (
    <button
      type="button"
      onClick={() => {
        onSelect(entry.id);
      }}
      aria-current={selected ? "true" : undefined}
      className={cn(
        "w-full rounded-lg border px-3 py-3 text-left transition-colors",
        selected
          ? "border-signal/35 bg-signal/[0.07]"
          : "border-line/60 bg-ink-950/35 hover:border-line hover:bg-ink-850/70",
      )}
    >
      <div className="flex items-start justify-between gap-2">
        <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-signal">
          {entry.incident_key}
        </span>
        <ChevronRight
          aria-hidden="true"
          className="size-3.5 shrink-0 text-mist-500"
        />
      </div>
      <p className="mt-1 break-words font-mono text-[10px] uppercase tracking-[0.1em] text-mist-300">
        {entry.action_type}
      </p>
      <p className="mt-1.5 inline-flex items-center gap-1 font-mono text-[9px] uppercase tracking-[0.1em] text-mist-500">
        <Clock3 aria-hidden="true" className="size-3" />
        {formatUtcDateTime(entry.applied_at)}
      </p>
    </button>
  );
}

function DiffTable({
  rows,
  changedOnly,
}: {
  readonly rows: readonly DryRunDiffRow[];
  readonly changedOnly: boolean;
}): ReactElement {
  const visibleRows = changedOnly
    ? rows.filter((row) => row.changed)
    : rows;

  if (visibleRows.length === 0) {
    return (
      <p className="rounded-lg border border-dashed border-line/70 bg-ink-950/30 px-3 py-4 text-xs text-mist-400">
        {changedOnly
          ? "No fields changed in this patch."
          : "The snapshots contain no scalar leaves to compare."}
      </p>
    );
  }

  return (
    <div className="max-h-[24rem] overflow-auto rounded-lg border border-line/60">
      <table
        aria-label="Audit before and after diff"
        className="w-full min-w-[36rem] border-collapse text-left"
      >
        <caption className="sr-only">
          Immutable before and after values recorded for this applied patch
        </caption>
        <thead className="sticky top-0 bg-ink-900">
          <tr className="border-b border-line/70">
            {["Path", "Before", "After"].map((label) => (
              <th
                key={label}
                scope="col"
                className="px-3 py-2 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500"
              >
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {visibleRows.map((row) => (
            <tr
              key={row.path}
              className={cn(
                "border-b border-line/40 last:border-b-0",
                row.changed ? "bg-mint/[0.03]" : "bg-transparent",
              )}
            >
              <th
                scope="row"
                className="px-3 py-2 align-top font-mono text-[10px] font-normal text-mist-300"
              >
                {row.path}
              </th>
              <td className="max-w-[18rem] break-all px-3 py-2 align-top font-mono text-[10px] text-mist-500">
                {row.before}
              </td>
              <td
                className={cn(
                  "max-w-[18rem] break-all px-3 py-2 align-top font-mono text-[10px]",
                  row.changed ? "text-mint" : "text-mist-400",
                )}
              >
                {row.after}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function SnapshotPanel({
  label,
  snapshot,
}: {
  readonly label: string;
  readonly snapshot: JsonObject;
}): ReactElement {
  return (
    <details className="rounded-lg border border-line/60 bg-ink-950/35">
      <summary className="cursor-pointer list-none px-3 py-2.5 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-300 transition-colors hover:text-signal">
        {label}
      </summary>
      <pre
        aria-label={`${label} JSON`}
        className="max-h-[20rem] overflow-auto whitespace-pre-wrap break-words border-t border-line/60 p-3 font-mono text-[10px] leading-relaxed text-mist-400"
      >
        {JSON.stringify(snapshot, null, 2)}
      </pre>
    </details>
  );
}

function AuditDetail({
  entry,
}: {
  readonly entry: PatchAuditLog;
}): ReactElement {
  const [changedOnly, setChangedOnly] = useState(false);
  const rows = useMemo(
    () => buildDryRunDiff(entry.before_snapshot, entry.after_snapshot),
    [entry.before_snapshot, entry.after_snapshot],
  );
  const changedCount = rows.filter((row) => row.changed).length;

  return (
    <section
      aria-labelledby="audit-detail-heading"
      className="panel overflow-hidden"
    >
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line/60 px-4 py-4 sm:px-5">
        <div className="min-w-0">
          <p className="eyebrow">Applied patch</p>
          <h2
            id="audit-detail-heading"
            className="mt-1 break-words text-lg font-medium text-mist-50"
          >
            {entry.incident_key} / {entry.action_type}
          </h2>
          <p className="mt-1 break-all font-mono text-[10px] uppercase tracking-[0.12em] text-mist-500">
            Audit {entry.id}
          </p>
        </div>
        <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-mint/30 bg-mint/[0.08] px-2 py-0.5 font-mono text-[9px] uppercase tracking-[0.14em] text-mint">
          <ShieldCheck aria-hidden="true" className="size-3" />
          Immutable
        </span>
      </div>

      <div className="space-y-4 p-4 sm:p-5">
        <dl className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {[
            {
              label: "Applied",
              value: formatUtcDateTime(entry.applied_at),
              mono: false,
            },
            {
              label: "Incident",
              value: entry.incident_key,
              mono: true,
            },
            {
              label: "Triage run",
              value: entry.triage_run_id ?? "Manual / not linked",
              mono: true,
            },
            {
              label: "Changed fields",
              value: `${String(changedCount)} of ${String(rows.length)}`,
              mono: true,
            },
          ].map((item) => (
            <div
              key={item.label}
              className="rounded-lg border border-line/60 bg-ink-950/40 p-3"
            >
              <dt className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
                {item.label}
              </dt>
              <dd
                className={cn(
                  "mt-1 break-all text-[11px] leading-relaxed text-mist-200",
                  item.mono && "font-mono text-[10px]",
                )}
              >
                {item.value}
              </dd>
            </div>
          ))}
        </dl>

        <section aria-labelledby="audit-summary-heading">
          <h3
            id="audit-summary-heading"
            className="font-mono text-[10px] uppercase tracking-[0.16em] text-mist-200"
          >
            Executed change
          </h3>
          <p className="mt-2 rounded-lg border border-line/60 bg-ink-950/40 px-3 py-2.5 text-xs leading-relaxed text-mist-300">
            {entry.executed_sql_summary}
          </p>
        </section>

        <div className="grid gap-3 lg:grid-cols-2">
          <section
            aria-labelledby="audit-note-heading"
            className="rounded-lg border border-line/60 bg-ink-950/35 p-3"
          >
            <h3
              id="audit-note-heading"
              className="flex items-center gap-1.5 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500"
            >
              <Fingerprint aria-hidden="true" className="size-3" />
              Operator note
            </h3>
            <p className="mt-2 text-xs leading-relaxed text-mist-300">
              {entry.operator_note.length === 0
                ? "No operator note was recorded."
                : entry.operator_note}
            </p>
          </section>
          <section
            aria-labelledby="audit-rollback-heading"
            className="rounded-lg border border-line/60 bg-ink-950/35 p-3"
          >
            <h3
              id="audit-rollback-heading"
              className="flex items-center gap-1.5 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500"
            >
              <History aria-hidden="true" className="size-3" />
              Rollback strategy
            </h3>
            <p className="mt-2 text-xs leading-relaxed text-mist-300">
              {entry.rollback_strategy}
            </p>
          </section>
        </div>

        <section aria-labelledby="audit-diff-heading">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3
              id="audit-diff-heading"
              className="font-mono text-[10px] uppercase tracking-[0.16em] text-mist-200"
            >
              Before / after snapshot
            </h3>
            <label className="inline-flex cursor-pointer items-center gap-2 font-mono text-[9px] uppercase tracking-[0.12em] text-mist-400">
              <input
                type="checkbox"
                checked={changedOnly}
                onChange={(event) => {
                  setChangedOnly(event.target.checked);
                }}
                className="size-3 accent-signal"
              />
              Changed fields only
            </label>
          </div>
          <div className="mt-2">
            <DiffTable rows={rows} changedOnly={changedOnly} />
          </div>
        </section>

        <div className="grid gap-2 lg:grid-cols-2">
          <SnapshotPanel label="Before snapshot" snapshot={entry.before_snapshot} />
          <SnapshotPanel label="After snapshot" snapshot={entry.after_snapshot} />
        </div>

        <p className="flex items-start gap-2 text-[11px] leading-relaxed text-mist-500">
          <TriangleAlert
            aria-hidden="true"
            className="mt-0.5 size-3.5 shrink-0 text-signal/70"
          />
          This ledger is append-only. Rows are written only by the guarded apply
          route after a signed dry-run approval; this viewer never mutates them.
        </p>
      </div>
    </section>
  );
}

/** Append-only patch audit ledger with immutable snapshot review. */
export function AuditLog(): ReactElement {
  const [needle, setNeedle] = useState("");
  const [actionFilter, setActionFilter] = useState("ALL");
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const auditQuery = useQuery({
    queryKey: AUDIT_QUERY_KEY,
    queryFn: () => apiClient.listAuditLogs({ limit: 100 }),
  });

  const entries = auditQuery.data ?? [];
  const normalizedNeedle = needle.trim().toLowerCase();
  const actionTypes = [
    ...new Set(entries.map((entry) => entry.action_type)),
  ].sort((left, right) => left.localeCompare(right));
  const filteredEntries = entries.filter(
    (entry) =>
      matchesSearch(entry, normalizedNeedle) &&
      (actionFilter === "ALL" || entry.action_type === actionFilter),
  );
  const selected =
    filteredEntries.find((entry) => entry.id === selectedId) ??
    filteredEntries[0];
  const incidentCount = new Set(entries.map((entry) => entry.incident_key)).size;

  function handleRefresh(): void {
    void auditQuery.refetch();
  }

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-5 border-b border-line/70 pb-6 xl:flex-row xl:items-end xl:justify-between">
        <div className="max-w-3xl">
          <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.18em] text-mist-500">
            <span className="rounded border border-line/80 bg-ink-900 px-1.5 py-0.5">
              AUD-04
            </span>
            <span>Patch ledger</span>
            <span aria-hidden="true" className="text-line">
              /
            </span>
            <span className="inline-flex items-center gap-1.5 text-mint">
              <BookLock aria-hidden="true" className="size-3" />
              Append-only
            </span>
          </div>
          <h1 className="mt-3 text-balance text-2xl font-semibold tracking-tight text-mist-50 sm:text-3xl">
            Every patch, permanently on record.
          </h1>
          <p className="mt-2 max-w-2xl text-sm leading-relaxed text-mist-400">
            Review the immutable history of applied remediations: the exact
            before and after snapshots, executed change, rollback strategy, and
            the operator note captured at approval time.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <div className="rounded-lg border border-line/70 bg-ink-900/70 px-3 py-2">
            <p className="font-mono text-[9px] uppercase tracking-[0.16em] text-mist-500">
              Ledger posture
            </p>
            <p className="mt-0.5 font-mono text-xs tabular-nums text-mist-200">
              {entries.length} patches / {incidentCount} incidents
            </p>
          </div>
          <button
            type="button"
            aria-label="Refresh audit ledger"
            onClick={handleRefresh}
            disabled={auditQuery.isFetching}
            className="inline-flex items-center gap-2 rounded-lg border border-line/80 bg-ink-900 px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-200 transition-colors hover:border-signal/40 hover:text-signal disabled:cursor-not-allowed disabled:opacity-60"
          >
            <RefreshCw
              aria-hidden="true"
              className={cn(
                "size-3.5",
                auditQuery.isFetching && "animate-spin",
              )}
            />
            {auditQuery.isFetching ? "Syncing" : "Refresh"}
          </button>
        </div>
      </header>

      <section aria-labelledby="audit-stats-heading" className="space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <p className="eyebrow">Ledger telemetry</p>
            <h2
              id="audit-stats-heading"
              className="mt-1 text-lg font-medium text-mist-50"
            >
              Applied remediation history
            </h2>
          </div>
          <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-mist-500">
            Newest-first · read-only
          </p>
        </div>

        <div className="grid gap-3 sm:grid-cols-3">
          {[
            {
              label: "Patches",
              value: entries.length,
              hint: "Signed dry-runs committed",
              icon: ScrollText,
              tone: "text-signal",
            },
            {
              label: "Incidents",
              value: incidentCount,
              hint: "Distinct incident keys",
              icon: Database,
              tone: "text-mint",
            },
            {
              label: "Action types",
              value: actionTypes.length,
              hint: "Typed remediation handlers",
              icon: FileClock,
              tone: "text-mist-300",
            },
          ].map((card) => {
            const Icon = card.icon;
            return (
              <article key={card.label} className="panel p-4">
                <div className="flex items-start justify-between gap-3">
                  <p className="font-mono text-[9px] uppercase tracking-[0.18em] text-mist-500">
                    {card.label}
                  </p>
                  <Icon
                    aria-hidden="true"
                    className={cn("size-3.5", card.tone)}
                  />
                </div>
                <p className="mt-3 font-mono text-2xl font-medium tabular-nums text-mist-50">
                  {card.value}
                </p>
                <p className="mt-1 text-[11px] leading-snug text-mist-500">
                  {card.hint}
                </p>
              </article>
            );
          })}
        </div>
      </section>

      <section aria-labelledby="audit-filter-heading" className="panel p-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <p className="eyebrow">Ledger filter</p>
            <h2
              id="audit-filter-heading"
              className="mt-1 text-lg font-medium text-mist-50"
            >
              Find an applied patch
            </h2>
          </div>
          <span className="font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
            {filteredEntries.length} of {entries.length} visible
          </span>
        </div>

        <div className="mt-3 grid gap-3 md:grid-cols-[minmax(0,1fr)_16rem]">
          <div>
            <label
              htmlFor="audit-search"
              className="block font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500"
            >
              Search incident, action, or note
            </label>
            <input
              id="audit-search"
              type="search"
              value={needle}
              onChange={(event) => {
                setNeedle(event.target.value);
              }}
              placeholder="SP-1001, RELEASE_STALE_LOCK_AND_REQUEUE, lock holder"
              className="mt-1 w-full rounded-lg border border-line/80 bg-ink-950/70 px-3 py-2 text-xs text-mist-200 placeholder:text-mist-500 focus:border-signal/50 focus:outline-none"
            />
          </div>
          <div>
            <label
              htmlFor="audit-action-filter"
              className="block font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500"
            >
              Action type
            </label>
            <select
              id="audit-action-filter"
              value={actionFilter}
              onChange={(event) => {
                setActionFilter(event.target.value);
              }}
              className="mt-1 w-full rounded-lg border border-line/80 bg-ink-950/70 px-3 py-2 font-mono text-[10px] text-mist-200 focus:border-signal/50 focus:outline-none"
            >
              <option value="ALL">All action types</option>
              {actionTypes.map((actionType) => (
                <option key={actionType} value={actionType}>
                  {actionType}
                </option>
              ))}
            </select>
          </div>
        </div>
      </section>

      <div className="grid gap-4 xl:grid-cols-[22rem_minmax(0,1fr)]">
        <section
          aria-labelledby="audit-ledger-heading"
          aria-busy={auditQuery.isPending}
          className="panel overflow-hidden"
        >
          <div className="border-b border-line/60 px-4 py-4">
            <p className="eyebrow">Ledger</p>
            <h2
              id="audit-ledger-heading"
              className="mt-1 text-lg font-medium text-mist-50"
            >
              Applied patches
            </h2>
            <p className="mt-1 font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
              Newest first · no delete or edit
            </p>
          </div>

          {auditQuery.isPending ? (
            <AuditSkeleton />
          ) : auditQuery.isError ? (
            <div className="p-3">
              <QueryError
                title="Audit ledger unavailable"
                error={auditQuery.error}
                onRetry={handleRefresh}
              />
            </div>
          ) : filteredEntries.length === 0 ? (
            <div className="flex flex-col items-center gap-2 px-4 py-10 text-center">
              <BookLock aria-hidden="true" className="size-6 text-mist-500" />
              <p className="text-sm font-medium text-mist-200">
                {entries.length === 0
                  ? "No patches recorded yet"
                  : "No patch matches this filter"}
              </p>
              <p className="max-w-xs text-xs leading-relaxed text-mist-500">
                {entries.length === 0
                  ? "Apply a dry-run remediation from the Triage Console to write the first immutable audit row."
                  : "Clear the search text or switch the action-type filter."}
              </p>
            </div>
          ) : (
            <div className="space-y-2 p-3">
              {filteredEntries.map((entry) => (
                <AuditListItem
                  key={entry.id}
                  entry={entry}
                  selected={selected?.id === entry.id}
                  onSelect={setSelectedId}
                />
              ))}
            </div>
          )}
        </section>

        {selected === undefined ? (
          <section className="panel grid min-h-[24rem] place-items-center p-6">
            <div className="max-w-sm text-center">
              <BookLock
                aria-hidden="true"
                className="mx-auto size-7 text-mist-500"
              />
              <h2 className="mt-3 text-lg font-medium text-mist-50">
                Select an audit row
              </h2>
              <p className="mt-1 text-sm leading-relaxed text-mist-400">
                Pick an applied patch to inspect its immutable snapshots,
                executed change, rollback plan, and operator note.
              </p>
            </div>
          </section>
        ) : (
          <AuditDetail key={selected.id} entry={selected} />
        )}
      </div>
    </div>
  );
}
