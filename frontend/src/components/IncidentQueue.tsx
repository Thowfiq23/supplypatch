import {
  ArrowUpRight,
  Clock3,
  Inbox,
  TriangleAlert,
} from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { Link } from "react-router-dom";

import { cn } from "@/lib/cn";
import {
  formatDuration,
  formatUtcDateTime,
  formatUtcTime,
} from "@/lib/format";
import type { Incident, IncidentStatus, Severity } from "@/types/api";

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

const STATUS_LABELS: Record<IncidentStatus, string> = {
  OPEN: "Open",
  TRIAGING: "Triaging",
  PATCH_READY: "Patch ready",
  RESOLVED: "Resolved",
};

type SlaTone = "breached" | "critical" | "warning" | "nominal" | "resolved";

const SLA_STYLES: Record<SlaTone, string> = {
  breached: "border-danger/40 bg-danger/[0.1] text-danger",
  critical: "border-signal/40 bg-signal/[0.1] text-signal",
  warning: "border-signal/25 bg-signal/[0.06] text-signal/90",
  nominal: "border-mint/20 bg-mint/[0.05] text-mint",
  resolved: "border-line/70 bg-ink-850 text-mist-500",
};

function useNow(): Date {
  const [now, setNow] = useState<Date>(() => new Date());

  useEffect(() => {
    const timer = window.setInterval(() => {
      setNow(new Date());
    }, 1_000);

    return () => {
      window.clearInterval(timer);
    };
  }, []);

  return now;
}

function calculateRemainingSeconds(incident: Incident, now: Date): number {
  const due = Date.parse(incident.sla_due_at);
  if (Number.isNaN(due)) {
    return incident.sla_remaining_seconds ?? 0;
  }

  const deltaMs = due - now.getTime();
  const seconds = Math.floor(Math.abs(deltaMs) / 1_000);
  return deltaMs >= 0 ? seconds : -seconds;
}

function resolveSlaTone(
  incident: Incident,
  remainingSeconds: number,
): SlaTone {
  if (incident.status === "RESOLVED") {
    return "resolved";
  }
  if (remainingSeconds <= 0) {
    return "breached";
  }
  if (remainingSeconds <= 10 * 60) {
    return "critical";
  }
  if (remainingSeconds <= 30 * 60) {
    return "warning";
  }
  return "nominal";
}

function slaAriaLabel(incident: Incident, remainingSeconds: number): string {
  if (incident.status === "RESOLVED") {
    return `SLA timer stopped for ${incident.incident_key}`;
  }

  const duration = formatDuration(Math.abs(remainingSeconds));
  return remainingSeconds > 0
    ? `SLA ${duration} remaining for ${incident.incident_key}`
    : `SLA breached by ${duration} for ${incident.incident_key}`;
}

/** Sort active incidents by SLA urgency, keeping resolved rows last. */
export function sortIncidentsBySla(
  incidents: readonly Incident[],
): readonly Incident[] {
  return [...incidents].sort((left, right) => {
    const leftResolved = left.status === "RESOLVED";
    const rightResolved = right.status === "RESOLVED";

    if (leftResolved !== rightResolved) {
      return leftResolved ? 1 : -1;
    }

    const leftDue = Date.parse(left.sla_due_at);
    const rightDue = Date.parse(right.sla_due_at);
    if (
      !Number.isNaN(leftDue) &&
      !Number.isNaN(rightDue) &&
      leftDue !== rightDue
    ) {
      return leftDue - rightDue;
    }

    return left.incident_key.localeCompare(right.incident_key);
  });
}

function EmptyQueue(): ReactElement {
  return (
    <div className="flex flex-col items-center gap-3 px-6 py-14 text-center">
      <span className="grid size-11 place-items-center rounded-full border border-line/70 bg-ink-850 text-mist-500">
        <Inbox aria-hidden="true" className="size-5" />
      </span>
      <div>
        <p className="text-sm font-medium text-mist-200">
          No incidents in the queue
        </p>
        <p className="mt-1 text-xs text-mist-500">
          Inject a deterministic fault from the Chaos Lab to populate the
          control tower.
        </p>
      </div>
      <Link
        to="/chaos"
        className="inline-flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.16em] text-signal transition-colors hover:text-mist-50"
      >
        Open Chaos Lab
        <ArrowUpRight aria-hidden="true" className="size-3" />
      </Link>
    </div>
  );
}

interface IncidentQueueProps {
  readonly incidents: readonly Incident[];
}

/** SLA-sorted incident queue with live countdown badges. */
export function IncidentQueue({
  incidents,
}: IncidentQueueProps): ReactElement {
  const now = useNow();
  const ordered = sortIncidentsBySla(incidents);

  if (ordered.length === 0) {
    return <EmptyQueue />;
  }

  return (
    <ul
      aria-label="SLA-sorted incident queue"
      className="divide-y divide-line/50"
    >
      {ordered.map((incident) => {
        const remaining = calculateRemainingSeconds(incident, now);
        const tone = resolveSlaTone(incident, remaining);
        const isResolved = incident.status === "RESOLVED";
        const triagePath = `/incidents/${encodeURIComponent(incident.id)}`;

        return (
          <li
            key={incident.id}
            className={cn(
              "group px-4 py-4 transition-colors hover:bg-ink-850/50 sm:px-5",
              isResolved && "opacity-70",
            )}
          >
            <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:gap-5">
              <div className="flex min-w-0 flex-1 items-start gap-3">
                <span
                  className={cn(
                    "mt-0.5 inline-flex shrink-0 items-center rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold tracking-[0.08em]",
                    SEVERITY_STYLES[incident.severity],
                  )}
                >
                  {incident.severity}
                </span>
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-500">
                    <span>{incident.incident_key}</span>
                    <span aria-hidden="true" className="text-line">
                      /
                    </span>
                    <span>{incident.scenario_code ?? "MANUAL"}</span>
                    <span aria-hidden="true" className="text-line">
                      /
                    </span>
                    <span className="text-mist-400">{incident.error_code}</span>
                  </div>
                  <Link
                    to={triagePath}
                    className="mt-1 block truncate text-sm font-medium text-mist-50 transition-colors hover:text-signal"
                  >
                    {incident.title}
                  </Link>
                  <p className="mt-1 line-clamp-1 text-xs text-mist-400">
                    {incident.description}
                  </p>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2 lg:flex-nowrap">
                <span
                  className={cn(
                    "inline-flex items-center rounded-full border px-2 py-0.5 font-mono text-[9px] uppercase tracking-[0.14em]",
                    STATUS_STYLES[incident.status],
                  )}
                >
                  {STATUS_LABELS[incident.status]}
                </span>

                <div className="flex flex-col items-start gap-0.5">
                  <span
                    role="timer"
                    aria-label={slaAriaLabel(incident, remaining)}
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono text-[10px] uppercase tracking-[0.12em] tabular-nums",
                      SLA_STYLES[tone],
                    )}
                  >
                    {tone === "breached" ? (
                      <TriangleAlert
                        aria-hidden="true"
                        className="size-3 shrink-0"
                      />
                    ) : (
                      <Clock3 aria-hidden="true" className="size-3 shrink-0" />
                    )}
                    <span>
                      {isResolved
                        ? "Stopped"
                        : `${tone === "breached" ? "+" : ""}${formatDuration(Math.abs(remaining))}`}
                    </span>
                  </span>
                  <span
                    title={formatUtcDateTime(incident.sla_due_at)}
                    className="font-mono text-[9px] uppercase tracking-[0.1em] text-mist-500"
                  >
                    Due {formatUtcTime(incident.sla_due_at)} UTC
                  </span>
                </div>

                <Link
                  to={triagePath}
                  aria-label={`Open triage for ${incident.incident_key}`}
                  className="ml-auto inline-flex size-8 shrink-0 items-center justify-center rounded-lg border border-line/70 text-mist-500 transition-colors hover:border-signal/40 hover:text-signal lg:ml-1"
                >
                  <ArrowUpRight aria-hidden="true" className="size-4" />
                </Link>
              </div>
            </div>
          </li>
        );
      })}
    </ul>
  );
}
