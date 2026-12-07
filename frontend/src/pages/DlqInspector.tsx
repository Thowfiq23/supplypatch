import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArchiveX,
  CheckCircle2,
  Clock3,
  FileJson,
  Loader2,
  Play,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { useState, type ReactElement } from "react";

import { ApiError, apiClient } from "@/api/client";
import { QueryError } from "@/components/QueryError";
import { cn } from "@/lib/cn";
import { formatUtcDateTime } from "@/lib/format";
import type {
  DlqEntry,
  DlqStatus,
  JsonObject,
  ValidationIssue,
} from "@/types/api";

const DLQ_QUERY_KEY = ["dlq-entries"] as const;
const STATUS_FILTERS = ["ALL", "FAILED", "REPLAYED", "DISCARDED"] as const;
type StatusFilter = (typeof STATUS_FILTERS)[number];
type PayloadMode = "edit" | "raw";

const STATUS_LABELS: Record<DlqStatus, string> = {
  FAILED: "Failed",
  REPLAYED: "Replayed",
  DISCARDED: "Discarded",
};

const STATUS_STYLES: Record<DlqStatus, string> = {
  FAILED: "border-danger/30 bg-danger/[0.08] text-danger",
  REPLAYED: "border-mint/30 bg-mint/[0.08] text-mint",
  DISCARDED: "border-mist-500/30 bg-ink-800 text-mist-300",
};

function isJsonObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isValidationIssue(value: unknown): value is ValidationIssue {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

interface ParsedPayload {
  readonly value: JsonObject | null;
  readonly error: string | null;
}

function parsePayload(text: string): ParsedPayload {
  try {
    const parsed: unknown = JSON.parse(text);
    if (!isJsonObject(parsed)) {
      return {
        value: null,
        error: "The patched payload must be a JSON object.",
      };
    }
    return { value: parsed, error: null };
  } catch (error) {
    return {
      value: null,
      error: error instanceof Error ? error.message : "Invalid JSON.",
    };
  }
}

function formatIssuePath(
  loc: readonly (string | number)[] | undefined,
): string {
  if (loc === undefined || loc.length === 0) {
    return "payload";
  }
  return loc.reduce<string>((path, segment) => {
    if (typeof segment === "number") {
      return `${path}[${String(segment)}]`;
    }
    return path.length === 0 ? segment : `${path}.${segment}`;
  }, "");
}

function issuesFromError(error: unknown): readonly ValidationIssue[] {
  if (!(error instanceof ApiError)) {
    return [];
  }
  const raw: unknown = error.details.errors;
  if (!Array.isArray(raw)) {
    return [];
  }
  return raw.filter(
    (issue: unknown): issue is ValidationIssue => isValidationIssue(issue),
  );
}

function StatusBadge({ status }: { readonly status: DlqStatus }): ReactElement {
  return (
    <span
      className={cn(
        "inline-flex shrink-0 items-center rounded-full border px-2 py-0.5 font-mono text-[9px] uppercase tracking-[0.14em]",
        STATUS_STYLES[status],
      )}
    >
      {STATUS_LABELS[status]}
    </span>
  );
}

function ValidationIssueList({
  issues,
}: {
  readonly issues: readonly ValidationIssue[];
}): ReactElement {
  if (issues.length === 0) {
    return (
      <p className="rounded-lg border border-dashed border-line/70 bg-ink-950/30 px-3 py-2.5 text-xs text-mist-400">
        No validation issues recorded.
      </p>
    );
  }

  return (
    <ul className="space-y-2">
      {issues.map((issue, index) => (
        <li
          key={`${formatIssuePath(issue.loc)}-${String(index)}`}
          className="rounded-lg border border-danger/20 bg-danger/[0.04] px-3 py-2"
        >
          <code className="break-all font-mono text-[10px] text-danger">
            {formatIssuePath(issue.loc)}
          </code>
          <p className="mt-0.5 text-xs leading-relaxed text-mist-300">
            {issue.msg ?? "Validation failed."}
          </p>
          {issue.type === undefined ? null : (
            <p className="mt-0.5 font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
              {issue.type}
            </p>
          )}
        </li>
      ))}
    </ul>
  );
}

function QueueSkeleton(): ReactElement {
  return (
    <div aria-hidden="true" className="animate-pulse space-y-2 p-3">
      {[0, 1, 2].map((index) => (
        <div
          key={index}
          className="rounded-lg border border-line/60 bg-ink-950/40 p-3"
        >
          <div className="h-2 w-1/3 rounded bg-ink-800" />
          <div className="mt-3 h-2 w-4/5 rounded bg-ink-800/80" />
          <div className="mt-2 h-2 w-2/3 rounded bg-ink-800/80" />
        </div>
      ))}
    </div>
  );
}

function QueueItem({
  entry,
  selected,
  onSelect,
}: {
  readonly entry: DlqEntry;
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
        <div className="min-w-0">
          <p className="truncate font-mono text-[10px] uppercase tracking-[0.12em] text-mist-500">
            {entry.source_system}
          </p>
          <p className="mt-1 break-all font-mono text-[10px] text-mist-300">
            {entry.idempotency_key}
          </p>
        </div>
        <StatusBadge status={entry.status} />
      </div>
      <p className="mt-2 break-all font-mono text-[10px] text-signal/90">
        {entry.error_code}
      </p>
      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[9px] uppercase tracking-[0.1em] text-mist-500">
        <span className="inline-flex items-center gap-1">
          <Clock3 aria-hidden="true" className="size-3" />
          {formatUtcDateTime(entry.created_at)}
        </span>
        <span>
          {entry.validation_errors.length} issue
          {entry.validation_errors.length === 1 ? "" : "s"}
        </span>
      </div>
    </button>
  );
}

interface DlqEditorProps {
  readonly entry: DlqEntry;
  readonly isReplaying: boolean;
  readonly replayError: unknown;
  readonly replayResult: DlqEntry | null;
  readonly onReplay: (payload: JsonObject) => void;
}

function DlqEditor({
  entry,
  isReplaying,
  replayError,
  replayResult,
  onReplay,
}: DlqEditorProps): ReactElement {
  const initialPayload = entry.patched_payload ?? entry.raw_payload;
  const [draft, setDraft] = useState(() =>
    JSON.stringify(initialPayload, null, 2),
  );
  const [mode, setMode] = useState<PayloadMode>("edit");
  const parsed = parsePayload(draft);
  const serverIssues = issuesFromError(replayError);
  const canReplay =
    entry.status === "FAILED" && !isReplaying && parsed.error === null;
  const editorId = `dlq-editor-${entry.id}`;

  function handleFormat(): void {
    if (parsed.value !== null) {
      setDraft(JSON.stringify(parsed.value, null, 2));
    }
  }

  function handleReset(): void {
    setDraft(JSON.stringify(entry.raw_payload, null, 2));
  }

  function handleReplay(): void {
    if (parsed.value !== null) {
      onReplay(parsed.value);
    }
  }

  return (
    <section
      aria-labelledby="dlq-editor-heading"
      className="rounded-lg border border-line/60 bg-ink-950/35"
    >
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line/60 px-3 py-3">
        <div>
          <p className="eyebrow">Payload workspace</p>
          <h3
            id="dlq-editor-heading"
            className="mt-1 text-sm font-medium text-mist-100"
          >
            Patch, validate &amp; replay
          </h3>
        </div>
        <div
          role="tablist"
          aria-label="Payload view"
          className="flex items-center gap-1 rounded-lg border border-line/60 bg-ink-950/60 p-1"
        >
          {(["edit", "raw"] as const).map((value) => (
            <button
              key={value}
              type="button"
              role="tab"
              aria-selected={mode === value}
              onClick={() => {
                setMode(value);
              }}
              className={cn(
                "rounded-md px-2 py-1 font-mono text-[9px] uppercase tracking-[0.12em] transition-colors",
                mode === value
                  ? "bg-ink-800 text-mist-100"
                  : "text-mist-500 hover:text-mist-300",
              )}
            >
              {value === "edit" ? "Patch editor" : "Raw payload"}
            </button>
          ))}
        </div>
      </div>

      <div className="space-y-3 p-3">
        {mode === "raw" ? (
          <pre
            aria-label="Raw DLQ payload"
            className="max-h-[24rem] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-line/60 bg-ink-950/70 p-3 font-mono text-[11px] leading-relaxed text-mist-300"
          >
            {JSON.stringify(entry.raw_payload, null, 2)}
          </pre>
        ) : (
          <>
            <label htmlFor={editorId} className="sr-only">
              Patched payload JSON
            </label>
            <textarea
              id={editorId}
              value={draft}
              onChange={(event) => {
                setDraft(event.target.value);
              }}
              spellCheck={false}
              rows={16}
              className="w-full resize-y rounded-lg border border-line/80 bg-ink-950/70 px-3 py-2 font-mono text-[11px] leading-relaxed text-mist-200 placeholder:text-mist-500 focus:border-signal/50 focus:outline-none"
            />

            {parsed.error === null ? null : (
              <p
                role="alert"
                className="rounded-lg border border-danger/30 bg-danger/[0.06] px-3 py-2 text-xs leading-relaxed text-danger"
              >
                JSON parse error: {parsed.error}
              </p>
            )}

            {serverIssues.length === 0 ? null : (
              <div
                role="alert"
                className="rounded-lg border border-danger/25 bg-danger/[0.04] p-3"
              >
                <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-danger">
                  Server validation
                </p>
                <div className="mt-2">
                  <ValidationIssueList issues={serverIssues} />
                </div>
              </div>
            )}

            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={handleReplay}
                disabled={!canReplay}
                className="inline-flex items-center gap-2 rounded-lg border border-mint/30 bg-mint/[0.08] px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-mint transition-colors hover:border-mint/60 hover:bg-mint/[0.12] disabled:cursor-not-allowed disabled:opacity-40"
              >
                {isReplaying ? (
                  <Loader2
                    aria-hidden="true"
                    className="size-3.5 animate-spin"
                  />
                ) : (
                  <Play aria-hidden="true" className="size-3.5" />
                )}
                {isReplaying ? "Replaying payload" : "Replay payload"}
              </button>
              <button
                type="button"
                onClick={handleFormat}
                disabled={parsed.error !== null}
                className="inline-flex items-center gap-1.5 rounded-lg border border-line/80 bg-ink-900 px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.12em] text-mist-300 transition-colors hover:border-signal/40 hover:text-signal disabled:cursor-not-allowed disabled:opacity-40"
              >
                <FileJson aria-hidden="true" className="size-3" />
                Format JSON
              </button>
              <button
                type="button"
                onClick={handleReset}
                className="inline-flex items-center gap-1.5 rounded-lg border border-line/80 bg-ink-900 px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.12em] text-mist-300 transition-colors hover:border-signal/40 hover:text-signal"
              >
                <RotateCcw aria-hidden="true" className="size-3" />
                Reset to raw
              </button>
            </div>

            {entry.status === "FAILED" ? null : (
              <p className="rounded-lg border border-line/60 bg-ink-900/60 px-3 py-2 text-xs leading-relaxed text-mist-400">
                This entry is already{" "}
                <span className="font-mono text-mist-200">
                  {entry.status}
                </span>
                . Replay is disabled; the original payload remains available for
                audit.
              </p>
            )}

            {replayError === null ? null : (
              <QueryError title="Replay rejected" error={replayError} />
            )}

            {replayResult === null ? null : (
              <div
                role="status"
                className="flex items-start gap-3 rounded-lg border border-mint/30 bg-mint/[0.06] p-3"
              >
                <CheckCircle2
                  aria-hidden="true"
                  className="mt-0.5 size-4 shrink-0 text-mint"
                />
                <div className="min-w-0">
                  <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-mint">
                    Payload replayed
                  </p>
                  <p className="mt-1 text-xs leading-relaxed text-mist-300">
                    The DLQ row is{" "}
                    <span className="font-mono text-mint">REPLAYED</span> and
                    linked to order{" "}
                    <span className="break-all font-mono text-mist-100">
                      {replayResult.replayed_order_id ?? "unknown"}
                    </span>
                    .
                  </p>
                </div>
              </div>
            )}
          </>
        )}

        <p className="flex items-start gap-2 text-[11px] leading-relaxed text-mist-500">
          <ShieldCheck
            aria-hidden="true"
            className="mt-0.5 size-3.5 shrink-0 text-mint/70"
          />
          Replay is one-shot and atomic: the row locks, the order and allocation
          commit, and the DLQ status flips to REPLAYED in one transaction.
        </p>
      </div>
    </section>
  );
}

function DlqDetail({
  entry,
  isReplaying,
  replayError,
  replayResult,
  onReplay,
}: {
  readonly entry: DlqEntry;
  readonly isReplaying: boolean;
  readonly replayError: unknown;
  readonly replayResult: DlqEntry | null;
  readonly onReplay: (payload: JsonObject) => void;
}): ReactElement {
  return (
    <section
      aria-labelledby="dlq-detail-heading"
      className="panel overflow-hidden"
    >
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line/60 px-4 py-4 sm:px-5">
        <div className="min-w-0">
          <p className="eyebrow">Selected payload</p>
          <h2
            id="dlq-detail-heading"
            className="mt-1 break-words text-lg font-medium text-mist-50"
          >
            {entry.source_system} / {entry.error_code}
          </h2>
          <p className="mt-1 break-all font-mono text-[10px] uppercase tracking-[0.12em] text-mist-500">
            Idempotency {entry.idempotency_key}
          </p>
        </div>
        <StatusBadge status={entry.status} />
      </div>

      <div className="space-y-4 p-4 sm:p-5">
        <dl className="grid gap-3 sm:grid-cols-3">
          <div className="rounded-lg border border-line/60 bg-ink-950/40 p-3">
            <dt className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
              Received
            </dt>
            <dd className="mt-1 text-[11px] text-mist-200">
              {formatUtcDateTime(entry.created_at)}
            </dd>
          </div>
          <div className="rounded-lg border border-line/60 bg-ink-950/40 p-3">
            <dt className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
              Replayed
            </dt>
            <dd className="mt-1 text-[11px] text-mist-200">
              {entry.replayed_at === null
                ? "Not replayed"
                : formatUtcDateTime(entry.replayed_at)}
            </dd>
          </div>
          <div className="rounded-lg border border-line/60 bg-ink-950/40 p-3">
            <dt className="font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
              Order link
            </dt>
            <dd className="mt-1 break-all font-mono text-[10px] text-mist-200">
              {entry.replayed_order_id ?? "—"}
            </dd>
          </div>
        </dl>

        <section aria-labelledby="dlq-validation-heading">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3
              id="dlq-validation-heading"
              className="font-mono text-[10px] uppercase tracking-[0.16em] text-mist-200"
            >
              Original validation errors
            </h3>
            <span className="font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
              {entry.validation_errors.length} issue
              {entry.validation_errors.length === 1 ? "" : "s"}
            </span>
          </div>
          <div className="mt-2">
            <ValidationIssueList issues={entry.validation_errors} />
          </div>
        </section>

        <DlqEditor
          key={entry.id}
          entry={entry}
          isReplaying={isReplaying}
          replayError={replayError}
          replayResult={replayResult}
          onReplay={onReplay}
        />
      </div>
    </section>
  );
}

/** DLQ queue, JSON patch editor, and atomic replay surface. */
export function DlqInspector(): ReactElement {
  const queryClient = useQueryClient();
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("ALL");
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const entriesQuery = useQuery({
    queryKey: DLQ_QUERY_KEY,
    queryFn: () => apiClient.listDlqEntries({ limit: 100 }),
  });

  const replayMutation = useMutation({
    mutationFn: (input: {
      readonly id: string;
      readonly payload: JsonObject;
    }) =>
      apiClient.replayDlqEntry(input.id, {
        patched_payload: input.payload,
      }),
    onSuccess: (updated) => {
      queryClient.setQueryData<readonly DlqEntry[]>(
        DLQ_QUERY_KEY,
        (current) =>
          current === undefined
            ? current
            : current.map((entry) =>
                entry.id === updated.id ? updated : entry,
              ),
      );
    },
  });

  const entries = entriesQuery.data ?? [];
  const counts = {
    total: entries.length,
    failed: entries.filter((entry) => entry.status === "FAILED").length,
    replayed: entries.filter((entry) => entry.status === "REPLAYED").length,
    discarded: entries.filter((entry) => entry.status === "DISCARDED").length,
  };
  const filteredEntries =
    statusFilter === "ALL"
      ? entries
      : entries.filter((entry) => entry.status === statusFilter);
  const selected =
    filteredEntries.find((entry) => entry.id === selectedId) ??
    filteredEntries[0];
  const replayForSelected =
    selected !== undefined && replayMutation.variables?.id === selected.id;
  const isReplaying = replayForSelected && replayMutation.isPending;
  const replayError =
    replayForSelected && replayMutation.isError ? replayMutation.error : null;
  const replayResult =
    selected !== undefined && replayMutation.data?.id === selected.id
      ? replayMutation.data
      : null;

  function handleRefresh(): void {
    void entriesQuery.refetch();
  }

  function handleReplay(payload: JsonObject): void {
    if (selected === undefined) {
      return;
    }
    replayMutation.mutate({ id: selected.id, payload });
  }

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-5 border-b border-line/70 pb-6 xl:flex-row xl:items-end xl:justify-between">
        <div className="max-w-3xl">
          <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.18em] text-mist-500">
            <span className="rounded border border-line/80 bg-ink-900 px-1.5 py-0.5">
              DLQ-03
            </span>
            <span>Integration recovery</span>
            <span aria-hidden="true" className="text-line">
              /
            </span>
            <span className="inline-flex items-center gap-1.5 text-signal">
              <span
                aria-hidden="true"
                className="size-1.5 animate-pulse-soft rounded-full bg-signal"
              />
              Live queue
            </span>
          </div>
          <h1 className="mt-3 text-balance text-2xl font-semibold tracking-tight text-mist-50 sm:text-3xl">
            Dead-letter queue inspector.
          </h1>
          <p className="mt-2 max-w-2xl text-sm leading-relaxed text-mist-400">
            Inspect malformed partner payloads, patch the invalid fields in
            place, and replay the corrected order once into the OMS. Every replay
            is transactional and leaves the original payload untouched.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <div className="rounded-lg border border-line/70 bg-ink-900/70 px-3 py-2">
            <p className="font-mono text-[9px] uppercase tracking-[0.16em] text-mist-500">
              Queue posture
            </p>
            <p className="mt-0.5 font-mono text-xs tabular-nums text-mist-200">
              {counts.failed} failed / {counts.replayed} replayed
            </p>
          </div>
          <button
            type="button"
            aria-label="Refresh DLQ queue"
            onClick={handleRefresh}
            disabled={entriesQuery.isFetching}
            className="inline-flex items-center gap-2 rounded-lg border border-line/80 bg-ink-900 px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-200 transition-colors hover:border-signal/40 hover:text-signal disabled:cursor-not-allowed disabled:opacity-60"
          >
            <RefreshCw
              aria-hidden="true"
              className={cn(
                "size-3.5",
                entriesQuery.isFetching && "animate-spin",
              )}
            />
            {entriesQuery.isFetching ? "Syncing" : "Refresh"}
          </button>
        </div>
      </header>

      <section aria-labelledby="dlq-stats-heading" className="space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <p className="eyebrow">Queue telemetry</p>
            <h2
              id="dlq-stats-heading"
              className="mt-1 text-lg font-medium text-mist-50"
            >
              Partner payload pressure
            </h2>
          </div>
          <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-mist-500">
            {counts.total} entries loaded
          </p>
        </div>

        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {[
            {
              label: "Failed",
              value: counts.failed,
              hint: "Awaiting a corrected replay",
              icon: AlertTriangle,
              tone: "text-danger",
            },
            {
              label: "Replayed",
              value: counts.replayed,
              hint: "Linked to an OMS order",
              icon: CheckCircle2,
              tone: "text-mint",
            },
            {
              label: "Discarded",
              value: counts.discarded,
              hint: "Abandoned with audit history",
              icon: XCircle,
              tone: "text-mist-400",
            },
            {
              label: "Total",
              value: counts.total,
              hint: "Newest-first integration DLQ",
              icon: ArchiveX,
              tone: "text-signal",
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

      <div className="grid gap-4 xl:grid-cols-[22rem_minmax(0,1fr)]">
        <section
          aria-labelledby="dlq-queue-heading"
          aria-busy={entriesQuery.isPending}
          className="panel overflow-hidden"
        >
          <div className="border-b border-line/60 px-4 py-4">
            <p className="eyebrow">Queue</p>
            <h2
              id="dlq-queue-heading"
              className="mt-1 text-lg font-medium text-mist-50"
            >
              Partner payloads
            </h2>
            <div
              role="group"
              aria-label="Filter DLQ entries by status"
              className="mt-3 flex flex-wrap gap-1.5"
            >
              {STATUS_FILTERS.map((filter) => (
                <button
                  key={filter}
                  type="button"
                  aria-pressed={statusFilter === filter}
                  onClick={() => {
                    setStatusFilter(filter);
                  }}
                  className={cn(
                    "rounded-md border px-2 py-1 font-mono text-[9px] uppercase tracking-[0.12em] transition-colors",
                    statusFilter === filter
                      ? "border-signal/35 bg-signal/[0.08] text-signal"
                      : "border-line/70 bg-ink-950/40 text-mist-500 hover:text-mist-300",
                  )}
                >
                  {filter === "ALL" ? "All" : STATUS_LABELS[filter]}
                </button>
              ))}
            </div>
          </div>

          {entriesQuery.isPending ? (
            <QueueSkeleton />
          ) : entriesQuery.isError ? (
            <div className="p-3">
              <QueryError
                title="DLQ queue unavailable"
                error={entriesQuery.error}
                onRetry={handleRefresh}
              />
            </div>
          ) : filteredEntries.length === 0 ? (
            <div className="flex flex-col items-center gap-2 px-4 py-10 text-center">
              <ArchiveX
                aria-hidden="true"
                className="size-6 text-mist-500"
              />
              <p className="text-sm font-medium text-mist-200">
                No entries in this view
              </p>
              <p className="max-w-xs text-xs leading-relaxed text-mist-500">
                Trigger INC-03 in the Chaos Lab to seed malformed partner
                payloads, or switch the status filter.
              </p>
            </div>
          ) : (
            <div className="space-y-2 p-3">
              {filteredEntries.map((entry) => (
                <QueueItem
                  key={entry.id}
                  entry={entry}
                  selected={selected?.id === entry.id}
                  onSelect={(id) => {
                    setSelectedId(id);
                    replayMutation.reset();
                  }}
                />
              ))}
            </div>
          )}
        </section>

        {selected === undefined ? (
          <section className="panel grid min-h-[24rem] place-items-center p-6">
            <div className="max-w-sm text-center">
              <ArchiveX
                aria-hidden="true"
                className="mx-auto size-7 text-mist-500"
              />
              <h2 className="mt-3 text-lg font-medium text-mist-50">
                Select a payload
              </h2>
              <p className="mt-1 text-sm leading-relaxed text-mist-400">
                Pick a failed partner payload from the queue to inspect its
                validation errors and open the JSON patch editor.
              </p>
            </div>
          </section>
        ) : (
          <DlqDetail
            entry={selected}
            isReplaying={isReplaying}
            replayError={replayError}
            replayResult={replayResult}
            onReplay={handleReplay}
          />
        )}
      </div>
    </div>
  );
}
