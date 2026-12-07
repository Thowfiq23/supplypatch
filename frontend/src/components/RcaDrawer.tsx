import { useQuery } from "@tanstack/react-query";
import {
  Check,
  Copy,
  Download,
  FileText,
  X,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactElement } from "react";

import { apiClient } from "@/api/client";
import { QueryError } from "@/components/QueryError";

interface RcaDrawerProps {
  readonly open: boolean;
  readonly incidentId: string;
  readonly incidentKey: string;
  readonly onClose: () => void;
}

function RcaSkeleton(): ReactElement {
  return (
    <div aria-hidden="true" className="animate-pulse space-y-3 p-5">
      <div className="h-3 w-1/3 rounded bg-ink-800" />
      <div className="h-2 w-full rounded bg-ink-800/80" />
      <div className="h-2 w-5/6 rounded bg-ink-800/80" />
      <div className="h-2 w-2/3 rounded bg-ink-800/80" />
      <div className="mt-6 h-40 rounded-lg bg-ink-850" />
    </div>
  );
}

/** Slide-over Markdown export with copy and download affordances. */
export function RcaDrawer({
  open,
  incidentId,
  incidentKey,
  onClose,
}: RcaDrawerProps): ReactElement | null {
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const [copyState, setCopyState] = useState<"idle" | "copied" | "error">(
    "idle",
  );

  const rcaQuery = useQuery({
    queryKey: ["incident-rca", incidentId],
    queryFn: () => apiClient.getIncidentRca(incidentId),
    enabled: open,
  });

  useEffect(() => {
    if (!open) {
      return;
    }

    closeButtonRef.current?.focus();
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";

    function handleKeyDown(event: KeyboardEvent): void {
      if (event.key === "Escape") {
        onClose();
      }
    }

    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.body.style.overflow = previousOverflow;
    };
  }, [onClose, open]);

  if (!open) {
    return null;
  }

  const markdown = rcaQuery.data ?? "";
  const canExport = markdown.length > 0 && !rcaQuery.isPending;

  async function copyMarkdown(): Promise<void> {
    try {
      await navigator.clipboard.writeText(markdown);
      setCopyState("copied");
    } catch {
      setCopyState("error");
    }
  }

  function downloadMarkdown(): void {
    if (!canExport) {
      return;
    }

    const blob = new Blob([markdown], {
      type: "text/markdown;charset=utf-8",
    });
    const objectUrl = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = objectUrl;
    anchor.download = `RCA-${incidentKey}.md`;
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    window.setTimeout(() => {
      URL.revokeObjectURL(objectUrl);
    }, 0);
  }

  return (
    <div className="fixed inset-0 z-50">
      <button
        type="button"
        aria-label="Dismiss RCA drawer"
        onClick={onClose}
        className="absolute inset-0 h-full w-full bg-ink-950/75 backdrop-blur-sm"
      />
      <aside
        role="dialog"
        aria-modal="true"
        aria-labelledby="rca-drawer-title"
        className="absolute inset-y-0 right-0 flex w-full max-w-2xl flex-col border-l border-line/80 bg-ink-900 shadow-panel"
      >
        <header className="shrink-0 border-b border-line/70 px-4 py-4 sm:px-5">
          <div className="flex items-start justify-between gap-3">
            <div className="flex min-w-0 items-start gap-3">
              <span className="grid size-9 shrink-0 place-items-center rounded-lg border border-signal/25 bg-signal/[0.06] text-signal">
                <FileText aria-hidden="true" className="size-4" />
              </span>
              <div className="min-w-0">
                <p className="eyebrow">Evidence export</p>
                <h2
                  id="rca-drawer-title"
                  className="mt-1 truncate text-lg font-medium text-mist-50"
                >
                  RCA Markdown
                </h2>
                <p className="mt-1 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-500">
                  {incidentKey} · generated from persisted evidence
                </p>
              </div>
            </div>
            <button
              ref={closeButtonRef}
              type="button"
              aria-label="Close RCA drawer"
              onClick={onClose}
              className="inline-flex size-8 shrink-0 items-center justify-center rounded-lg border border-line/80 text-mist-400 transition-colors hover:border-signal/40 hover:text-signal"
            >
              <X aria-hidden="true" className="size-4" />
            </button>
          </div>

          <div className="mt-4 flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={() => {
                void copyMarkdown();
              }}
              disabled={!canExport}
              className="inline-flex items-center gap-1.5 rounded-lg border border-line/80 bg-ink-950/60 px-2.5 py-1.5 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-200 transition-colors hover:border-signal/40 hover:text-signal disabled:cursor-not-allowed disabled:opacity-40"
            >
              {copyState === "copied" ? (
                <Check aria-hidden="true" className="size-3 text-mint" />
              ) : (
                <Copy aria-hidden="true" className="size-3" />
              )}
              {copyState === "copied"
                ? "Copied"
                : copyState === "error"
                  ? "Copy failed"
                  : "Copy Markdown"}
            </button>
            <button
              type="button"
              onClick={downloadMarkdown}
              disabled={!canExport}
              className="inline-flex items-center gap-1.5 rounded-lg border border-line/80 bg-ink-950/60 px-2.5 py-1.5 font-mono text-[9px] uppercase tracking-[0.14em] text-mist-200 transition-colors hover:border-mint/40 hover:text-mint disabled:cursor-not-allowed disabled:opacity-40"
            >
              <Download aria-hidden="true" className="size-3" />
              Download Markdown
            </button>
            {canExport ? (
              <span className="font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
                {markdown.length.toLocaleString("en-IN")} chars
              </span>
            ) : null}
          </div>
        </header>

        <div className="min-h-0 flex-1 overflow-y-auto">
          {rcaQuery.isPending ? (
            <RcaSkeleton />
          ) : rcaQuery.isError ? (
            <div className="p-4 sm:p-5">
              <QueryError
                title="RCA export unavailable"
                error={rcaQuery.error}
                onRetry={() => {
                  void rcaQuery.refetch();
                }}
              />
            </div>
          ) : (
            <div className="p-4 sm:p-5">
              <p className="mb-3 rounded-lg border border-mint/20 bg-mint/[0.04] px-3 py-2 font-mono text-[9px] uppercase tracking-[0.14em] text-mint/90">
                Deterministic export · no LLM call · audit-ready Markdown
              </p>
              <pre
                aria-label="RCA Markdown report"
                className="whitespace-pre-wrap break-words rounded-xl border border-line/70 bg-ink-950/60 p-4 font-mono text-[11px] leading-relaxed text-mist-200"
              >
                {markdown}
              </pre>
            </div>
          )}
        </div>
      </aside>
    </div>
  );
}
