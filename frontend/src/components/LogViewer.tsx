import { Search, TerminalSquare, X } from "lucide-react";
import { useMemo, useState, type ReactElement } from "react";

import { cn } from "@/lib/cn";
import { formatUtcDateTime } from "@/lib/format";
import type { IncidentLog, LogLevel } from "@/types/api";

type LevelFilter = "ALL" | LogLevel;

const LEVEL_OPTIONS: readonly LevelFilter[] = [
  "ALL",
  "DEBUG",
  "INFO",
  "WARNING",
  "ERROR",
  "CRITICAL",
];

const LEVEL_STYLES: Record<LogLevel, string> = {
  DEBUG: "border-line/70 bg-ink-850 text-mist-500",
  INFO: "border-mint/20 bg-mint/[0.05] text-mint",
  WARNING: "border-signal/30 bg-signal/[0.07] text-signal",
  ERROR: "border-danger/30 bg-danger/[0.07] text-danger",
  CRITICAL: "border-danger/50 bg-danger/[0.14] text-danger",
};

function logSearchText(log: IncidentLog): string {
  return [
    log.service,
    log.event,
    log.message,
    log.correlation_id,
    JSON.stringify(log.context_json),
  ]
    .join(" ")
    .toLowerCase();
}

interface LogViewerProps {
  readonly logs: readonly IncidentLog[];
}

/** Correlated structured-log timeline with level and free-text filters. */
export function LogViewer({ logs }: LogViewerProps): ReactElement {
  const [level, setLevel] = useState<LevelFilter>("ALL");
  const [query, setQuery] = useState("");

  const orderedLogs = useMemo(
    () =>
      [...logs].sort((left, right) => {
        const leftTime = Date.parse(left.created_at);
        const rightTime = Date.parse(right.created_at);
        if (
          !Number.isNaN(leftTime) &&
          !Number.isNaN(rightTime) &&
          leftTime !== rightTime
        ) {
          return rightTime - leftTime;
        }
        return right.id - left.id;
      }),
    [logs],
  );

  const normalizedQuery = query.trim().toLowerCase();
  const filteredLogs = useMemo(
    () =>
      orderedLogs.filter((log) => {
        if (level !== "ALL" && log.level !== level) {
          return false;
        }
        return normalizedQuery.length === 0
          ? true
          : logSearchText(log).includes(normalizedQuery);
      }),
    [level, normalizedQuery, orderedLogs],
  );

  const hasFilters = level !== "ALL" || normalizedQuery.length > 0;

  function clearFilters(): void {
    setLevel("ALL");
    setQuery("");
  }

  return (
    <div>
      <div className="flex flex-col gap-3 border-b border-line/60 px-4 py-4 sm:px-5 xl:flex-row xl:items-center xl:justify-between">
        <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.12em] text-mist-500">
          <span>{logs.length} correlated events</span>
          <span aria-hidden="true" className="text-line">
            /
          </span>
          <span className={hasFilters ? "text-signal" : ""}>
            {filteredLogs.length} shown
          </span>
        </div>

        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <label className="relative block">
            <span className="sr-only">Filter logs</span>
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
              placeholder="Search events, messages, JSON"
              className="w-full rounded-lg border border-line/80 bg-ink-950/70 py-1.5 pl-8 pr-3 text-xs text-mist-200 placeholder:text-mist-500 focus:border-signal/50 focus:outline-none sm:w-60"
            />
          </label>
          <label className="flex items-center gap-2 rounded-lg border border-line/80 bg-ink-950/60 px-2.5 py-1.5 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500">
            Level
            <select
              value={level}
              onChange={(event) => {
                setLevel(event.target.value as LevelFilter);
              }}
              className="bg-transparent text-[10px] uppercase tracking-[0.12em] text-mist-200 focus:outline-none"
            >
              {LEVEL_OPTIONS.map((option) => (
                <option key={option} value={option} className="bg-ink-900">
                  {option}
                </option>
              ))}
            </select>
          </label>
        </div>
      </div>

      {logs.length === 0 ? (
        <div className="flex flex-col items-center gap-3 px-6 py-14 text-center">
          <span className="grid size-11 place-items-center rounded-full border border-line/70 bg-ink-850 text-mist-500">
            <TerminalSquare aria-hidden="true" className="size-5" />
          </span>
          <div>
            <p className="text-sm font-medium text-mist-200">
              No correlated logs yet
            </p>
            <p className="mt-1 text-xs text-mist-500">
              Trigger a Chaos Lab scenario to populate structured telemetry.
            </p>
          </div>
        </div>
      ) : filteredLogs.length === 0 ? (
        <div className="flex flex-col items-center gap-3 px-6 py-14 text-center">
          <span className="grid size-11 place-items-center rounded-full border border-line/70 bg-ink-850 text-mist-500">
            <X aria-hidden="true" className="size-5" />
          </span>
          <div>
            <p className="text-sm font-medium text-mist-200">
              No logs match this filter
            </p>
            <p className="mt-1 text-xs text-mist-500">
              Broadening the level or search term will restore the timeline.
            </p>
          </div>
          <button
            type="button"
            onClick={clearFilters}
            className="rounded-lg border border-line/80 bg-ink-900 px-3 py-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-200 transition-colors hover:border-signal/40 hover:text-signal"
          >
            Clear log filters
          </button>
        </div>
      ) : (
        <ol
          aria-label="Correlated log timeline"
          className="divide-y divide-line/40"
        >
          {filteredLogs.map((log) => (
            <li key={log.id} className="px-4 py-4 sm:px-5">
              <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                <span
                  className={cn(
                    "inline-flex items-center rounded border px-1.5 py-0.5 font-mono text-[9px] font-semibold uppercase tracking-[0.12em]",
                    LEVEL_STYLES[log.level],
                  )}
                >
                  {log.level}
                </span>
                <time
                  dateTime={log.created_at}
                  className="font-mono text-[10px] uppercase tracking-[0.1em] text-mist-500"
                >
                  {formatUtcDateTime(log.created_at)}
                </time>
                <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-mist-400">
                  {log.service}
                </span>
                <span className="ml-auto max-w-full truncate font-mono text-[10px] text-mist-500">
                  {log.correlation_id}
                </span>
              </div>
              <p className="mt-2 break-words font-mono text-[11px] text-signal/90">
                {log.event}
              </p>
              <p className="mt-1 text-xs leading-relaxed text-mist-300">
                {log.message}
              </p>
              <details className="group mt-3 rounded-lg border border-line/60 bg-ink-950/40">
                <summary className="cursor-pointer select-none px-3 py-2 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-500 transition-colors hover:text-mist-200">
                  JSON context
                </summary>
                <pre className="max-h-56 overflow-auto border-t border-line/50 px-3 py-3 font-mono text-[10px] leading-relaxed text-mist-300">
                  {JSON.stringify(log.context_json, null, 2)}
                </pre>
              </details>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
