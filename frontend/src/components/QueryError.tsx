import { AlertTriangle, RotateCcw } from "lucide-react";
import type { ReactElement } from "react";

import { ApiError } from "@/api/client";
import { cn } from "@/lib/cn";

interface QueryErrorProps {
  readonly title?: string;
  readonly error: unknown;
  readonly onRetry?: () => void;
  readonly retryLabel?: string;
  readonly className?: string;
}

interface ErrorSummary {
  readonly code: string;
  readonly message: string;
  readonly correlationId: string | null;
  readonly status: number | null;
}

function summarizeError(error: unknown): ErrorSummary {
  if (error instanceof ApiError) {
    return {
      code: error.code,
      message: error.message,
      correlationId: error.correlationId,
      status: error.status,
    };
  }

  if (error instanceof Error) {
    return {
      code: "CLIENT_ERROR",
      message: error.message,
      correlationId: null,
      status: null,
    };
  }

  return {
    code: "UNKNOWN_ERROR",
    message: "An unexpected error interrupted this request.",
    correlationId: null,
    status: null,
  };
}

/** Consistent failure surface for query and mutation errors. */
export function QueryError({
  title = "Unable to load this surface",
  error,
  onRetry,
  retryLabel = "Retry",
  className,
}: QueryErrorProps): ReactElement {
  const summary = summarizeError(error);

  return (
    <div
      role="alert"
      className={cn(
        "rounded-xl border border-danger/30 bg-danger/[0.07] p-5",
        className,
      )}
    >
      <div className="flex items-start gap-3">
        <span className="mt-0.5 grid size-8 shrink-0 place-items-center rounded-lg border border-danger/30 bg-danger/[0.08]">
          <AlertTriangle aria-hidden="true" className="size-4 text-danger" />
        </span>
        <div className="min-w-0 flex-1">
          <p className="font-mono text-[10px] uppercase tracking-[0.18em] text-danger/90">
            {summary.code}
            {summary.status === null ? "" : ` / HTTP ${summary.status}`}
          </p>
          <h3 className="mt-1 text-sm font-medium text-mist-50">{title}</h3>
          <p className="mt-1 text-sm leading-relaxed text-mist-400">
            {summary.message}
          </p>
          <div className="mt-3 flex flex-wrap items-center gap-3">
            {summary.correlationId === null ? null : (
              <p className="font-mono text-[10px] uppercase tracking-[0.12em] text-mist-500">
                correlation {summary.correlationId}
              </p>
            )}
            {onRetry === undefined ? null : (
              <button
                type="button"
                onClick={onRetry}
                className="inline-flex items-center gap-1.5 rounded-lg border border-line/80 bg-ink-900 px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-200 transition-colors hover:border-signal/40 hover:text-signal"
              >
                <RotateCcw aria-hidden="true" className="size-3" />
                {retryLabel}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
