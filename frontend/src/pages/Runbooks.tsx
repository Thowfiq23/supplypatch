import { useQuery } from "@tanstack/react-query";
import {
  BookOpenText,
  ChevronRight,
  FileText,
  Loader2,
  Search,
  Sparkles,
  Tag,
  X,
} from "lucide-react";
import { useState, type ReactElement, type SyntheticEvent } from "react";

import { apiClient } from "@/api/client";
import { QueryError } from "@/components/QueryError";
import { cn } from "@/lib/cn";
import { formatUtcDateTime } from "@/lib/format";
import type { Runbook, RunbookSearchResult } from "@/types/api";

const LIBRARY_QUERY_KEY = ["runbooks", "library"] as const;

interface SearchSubmission {
  readonly query: string;
  readonly errorCode: string;
}

function LibrarySkeleton(): ReactElement {
  return (
    <div aria-hidden="true" className="animate-pulse space-y-2 p-3">
      {[0, 1, 2, 3].map((index) => (
        <div
          key={index}
          className="rounded-lg border border-line/60 bg-ink-950/40 p-3"
        >
          <div className="h-2 w-1/4 rounded bg-ink-800" />
          <div className="mt-2 h-2 w-4/5 rounded bg-ink-800/80" />
          <div className="mt-2 h-2 w-1/2 rounded bg-ink-800/80" />
        </div>
      ))}
    </div>
  );
}

function SearchSkeleton(): ReactElement {
  return (
    <div aria-hidden="true" className="animate-pulse space-y-2 p-3">
      {[0, 1].map((index) => (
        <div
          key={index}
          className="rounded-lg border border-line/60 bg-ink-950/40 p-3"
        >
          <div className="h-2 w-1/3 rounded bg-ink-800" />
          <div className="mt-2 h-2 w-3/4 rounded bg-ink-800/80" />
        </div>
      ))}
    </div>
  );
}

function RunbookListItem({
  runbook,
  selected,
  onSelect,
}: {
  readonly runbook: Runbook;
  readonly selected: boolean;
  readonly onSelect: (code: string) => void;
}): ReactElement {
  return (
    <button
      type="button"
      onClick={() => {
        onSelect(runbook.runbook_code);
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
        <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-signal">
          {runbook.runbook_code}
        </span>
        <ChevronRight
          aria-hidden="true"
          className="size-3.5 shrink-0 text-mist-500"
        />
      </div>
      <p className="mt-1 text-xs font-medium leading-snug text-mist-100">
        {runbook.title}
      </p>
      <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 font-mono text-[9px] uppercase tracking-[0.1em] text-mist-500">
        <span>{runbook.category}</span>
        <span aria-hidden="true">/</span>
        <span>{runbook.error_codes.length} error codes</span>
      </div>
    </button>
  );
}

function SearchResultCard({
  result,
  selected,
  onSelect,
}: {
  readonly result: RunbookSearchResult;
  readonly selected: boolean;
  readonly onSelect: (code: string) => void;
}): ReactElement {
  const score = Math.max(0, Math.min(100, Math.round(result.score * 100)));

  return (
    <button
      type="button"
      onClick={() => {
        onSelect(result.runbook_code);
      }}
      aria-current={selected ? "true" : undefined}
      className={cn(
        "w-full rounded-lg border px-3 py-3 text-left transition-colors",
        selected
          ? "border-mint/35 bg-mint/[0.06]"
          : "border-line/60 bg-ink-950/35 hover:border-line hover:bg-ink-850/70",
      )}
    >
      <div className="flex items-start justify-between gap-2">
        <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-signal">
          {result.runbook_code}
        </span>
        <span className="font-mono text-[9px] uppercase tracking-[0.12em] tabular-nums text-mint">
          {score}% match
        </span>
      </div>
      <p className="mt-1 text-xs font-medium leading-snug text-mist-100">
        {result.title}
      </p>
      <div className="mt-2 h-1 overflow-hidden rounded-full bg-ink-800">
        <div
          className="h-full rounded-full bg-mint/70"
          style={{ width: `${String(score)}%` }}
        />
      </div>
    </button>
  );
}

function RunbookViewer({
  runbook,
}: {
  readonly runbook: Runbook | RunbookSearchResult | undefined;
}): ReactElement {
  if (runbook === undefined) {
    return (
      <section className="panel grid min-h-[28rem] place-items-center p-6">
        <div className="max-w-sm text-center">
          <BookOpenText
            aria-hidden="true"
            className="mx-auto size-7 text-mist-500"
          />
          <h2 className="mt-3 text-lg font-medium text-mist-50">
            Select a runbook
          </h2>
          <p className="mt-1 text-sm leading-relaxed text-mist-400">
            Browse the SOP library or run a hybrid search to open the exact
            Markdown source used by the triage copilot.
          </p>
        </div>
      </section>
    );
  }

  const isSearchResult = "score" in runbook;
  const score = isSearchResult
    ? Math.max(0, Math.min(100, Math.round(runbook.score * 100)))
    : null;

  return (
    <section
      aria-labelledby="runbook-viewer-heading"
      className="panel overflow-hidden"
    >
      <div className="border-b border-line/60 px-4 py-4 sm:px-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded border border-signal/25 bg-signal/[0.06] px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-[0.14em] text-signal">
                {runbook.runbook_code}
              </span>
              {score === null ? null : (
                <span className="rounded border border-mint/25 bg-mint/[0.06] px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-[0.12em] text-mint">
                  {score}% hybrid match
                </span>
              )}
            </div>
            <h2
              id="runbook-viewer-heading"
              className="mt-2 text-balance text-lg font-medium text-mist-50"
            >
              {runbook.title}
            </h2>
          </div>
          <FileText
            aria-hidden="true"
            className="size-4 shrink-0 text-mist-500"
          />
        </div>

        <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[9px] uppercase tracking-[0.1em] text-mist-500">
          {isSearchResult ? (
            <span>Ranked by FTS + local embeddings</span>
          ) : (
            <>
              <span className="inline-flex items-center gap-1">
                <Tag aria-hidden="true" className="size-3" />
                {runbook.category}
              </span>
              <span aria-hidden="true">/</span>
              <span>Updated {formatUtcDateTime(runbook.updated_at)}</span>
            </>
          )}
        </div>

        {isSearchResult ? null : (
          <div className="mt-2 flex flex-wrap gap-1.5">
            {runbook.error_codes.map((code) => (
              <span
                key={code}
                className="rounded border border-line/70 bg-ink-950/40 px-1.5 py-0.5 font-mono text-[9px] text-mist-400"
              >
                {code}
              </span>
            ))}
          </div>
        )}
      </div>

      <div className="p-4 sm:p-5">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <h3 className="font-mono text-[10px] uppercase tracking-[0.16em] text-mist-200">
            SOP source markdown
          </h3>
          <span className="font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
            Read-only knowledge base
          </span>
        </div>
        <pre
          aria-label={`${runbook.runbook_code} markdown`}
          className="max-h-[38rem] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-line/60 bg-ink-950/50 p-4 font-mono text-[11px] leading-relaxed text-mist-300"
        >
          {runbook.content_markdown}
        </pre>
      </div>
    </section>
  );
}

/** SOP library and live hybrid search surface. */
export function Runbooks(): ReactElement {
  const [query, setQuery] = useState("");
  const [errorCode, setErrorCode] = useState("");
  const [submitted, setSubmitted] = useState<SearchSubmission | null>(null);
  const [selectedCode, setSelectedCode] = useState<string | null>(null);

  const libraryQuery = useQuery({
    queryKey: LIBRARY_QUERY_KEY,
    queryFn: () => apiClient.listRunbooks({ limit: 100 }),
  });

  const submittedQuery = submitted?.query ?? "";
  const submittedErrorCode = submitted?.errorCode ?? "";
  const searchQuery = useQuery({
    queryKey: [
      "runbooks",
      "search",
      submittedQuery,
      submittedErrorCode,
    ] as const,
    queryFn: () =>
      apiClient.searchRunbooks({
        query: submittedQuery,
        errorCode:
          submittedErrorCode.length === 0 ? undefined : submittedErrorCode,
        limit: 10,
      }),
    enabled: submittedQuery.length > 0,
  });

  const runbooks = libraryQuery.data ?? [];
  const searchResults = searchQuery.data ?? [];
  const selectedSearch = searchResults.find(
    (runbook) => runbook.runbook_code === selectedCode,
  );
  const selectedLibrary = runbooks.find(
    (runbook) => runbook.runbook_code === selectedCode,
  );
  const selected =
    selectedSearch ?? selectedLibrary ?? searchResults[0] ?? runbooks[0];
  const knownErrorCodes = [
    ...new Set(runbooks.flatMap((runbook) => runbook.error_codes)),
  ].sort((left, right) => left.localeCompare(right));
  const categoryCount = new Set(
    runbooks.map((runbook) => runbook.category),
  ).size;

  function handleSearch(event: SyntheticEvent<HTMLFormElement>): void {
    event.preventDefault();
    const trimmedQuery = query.trim();
    if (trimmedQuery.length === 0) {
      return;
    }
    setSubmitted({
      query: trimmedQuery,
      errorCode: errorCode.trim(),
    });
  }

  function handleClearSearch(): void {
    setSubmitted(null);
    setQuery("");
    setErrorCode("");
  }

  function handleRefreshLibrary(): void {
    void libraryQuery.refetch();
  }

  return (
    <div className="space-y-6">
      <header className="flex flex-col gap-5 border-b border-line/70 pb-6 xl:flex-row xl:items-end xl:justify-between">
        <div className="max-w-3xl">
          <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.18em] text-mist-500">
            <span className="rounded border border-line/80 bg-ink-900 px-1.5 py-0.5">
              SOP-02
            </span>
            <span>Knowledge base</span>
            <span aria-hidden="true" className="text-line">
              /
            </span>
            <span className="inline-flex items-center gap-1.5 text-mint">
              <Sparkles aria-hidden="true" className="size-3" />
              Hybrid retrieval
            </span>
          </div>
          <h1 className="mt-3 text-balance text-2xl font-semibold tracking-tight text-mist-50 sm:text-3xl">
            Runbooks, grounded in evidence.
          </h1>
          <p className="mt-2 max-w-2xl text-sm leading-relaxed text-mist-400">
            Browse every SOP in the knowledge base or search with hybrid
            keyword and local-embedding retrieval. These are the exact sources
            the triage copilot cites when it proposes a remediation.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <div className="rounded-lg border border-line/70 bg-ink-900/70 px-3 py-2">
            <p className="font-mono text-[9px] uppercase tracking-[0.16em] text-mist-500">
              Library
            </p>
            <p className="mt-0.5 font-mono text-xs tabular-nums text-mist-200">
              {runbooks.length} SOPs / {categoryCount} categories
            </p>
          </div>
          <button
            type="button"
            aria-label="Refresh SOP library"
            onClick={handleRefreshLibrary}
            disabled={libraryQuery.isFetching}
            className="inline-flex items-center gap-2 rounded-lg border border-line/80 bg-ink-900 px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-mist-200 transition-colors hover:border-signal/40 hover:text-signal disabled:cursor-not-allowed disabled:opacity-60"
          >
            <BookOpenText aria-hidden="true" className="size-3.5" />
            {libraryQuery.isFetching ? "Syncing" : "Refresh"}
          </button>
        </div>
      </header>

      <section aria-labelledby="search-heading" className="panel p-4 sm:p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <p className="eyebrow">Retrieval</p>
            <h2
              id="search-heading"
              className="mt-1 text-lg font-medium text-mist-50"
            >
              Hybrid SOP search
            </h2>
          </div>
          <span className="rounded border border-line/70 bg-ink-950/40 px-2 py-1 font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
            FTS + fastembed · top 10
          </span>
        </div>

        <form
          onSubmit={handleSearch}
          className="mt-4 grid gap-3 lg:grid-cols-[minmax(0,1fr)_15rem_auto]"
        >
          <div>
            <label
              htmlFor="runbook-query"
              className="block font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500"
            >
              Search SOPs
            </label>
            <div className="relative mt-1">
              <Search
                aria-hidden="true"
                className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-mist-500"
              />
              <input
                id="runbook-query"
                type="search"
                value={query}
                onChange={(event) => {
                  setQuery(event.target.value);
                }}
                placeholder="e.g. negative ATP drift or malformed EDI quantity"
                className="w-full rounded-lg border border-line/80 bg-ink-950/70 py-2 pl-9 pr-3 text-xs text-mist-200 placeholder:text-mist-500 focus:border-signal/50 focus:outline-none"
              />
            </div>
          </div>

          <div>
            <label
              htmlFor="runbook-error-code"
              className="block font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500"
            >
              Error code (optional)
            </label>
            <input
              id="runbook-error-code"
              list="runbook-error-codes"
              value={errorCode}
              onChange={(event) => {
                setErrorCode(event.target.value);
              }}
              placeholder="EDI_SCHEMA_VALIDATION_FAILED"
              className="mt-1 w-full rounded-lg border border-line/80 bg-ink-950/70 px-3 py-2 font-mono text-[10px] text-mist-200 placeholder:text-mist-500 focus:border-signal/50 focus:outline-none"
            />
            <datalist id="runbook-error-codes">
              {knownErrorCodes.map((code) => (
                <option key={code} value={code} />
              ))}
            </datalist>
          </div>

          <div className="flex items-end gap-2">
            <button
              type="submit"
              disabled={query.trim().length === 0 || searchQuery.isFetching}
              className="inline-flex items-center gap-2 rounded-lg border border-signal/30 bg-signal/[0.08] px-3 py-2 font-mono text-[10px] uppercase tracking-[0.14em] text-signal transition-colors hover:border-signal/60 hover:bg-signal/[0.12] disabled:cursor-not-allowed disabled:opacity-40"
            >
              {searchQuery.isFetching ? (
                <Loader2 aria-hidden="true" className="size-3.5 animate-spin" />
              ) : (
                <Search aria-hidden="true" className="size-3.5" />
              )}
              {searchQuery.isFetching ? "Searching" : "Search"}
            </button>
            {submitted === null ? null : (
              <button
                type="button"
                onClick={handleClearSearch}
                className="inline-flex items-center gap-1.5 rounded-lg border border-line/80 bg-ink-900 px-2.5 py-2 font-mono text-[10px] uppercase tracking-[0.12em] text-mist-300 transition-colors hover:border-signal/40 hover:text-signal"
              >
                <X aria-hidden="true" className="size-3" />
                Clear
              </button>
            )}
          </div>
        </form>

        {submitted === null ? (
          <p className="mt-3 text-xs leading-relaxed text-mist-500">
            Search returns ranked SOPs with a normalized hybrid score. Add an
            error code to boost exact operational matches.
          </p>
        ) : (
          <div className="mt-4 border-t border-line/60 pt-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="font-mono text-[10px] uppercase tracking-[0.16em] text-mist-200">
                Results for “{submitted.query}”
              </h3>
              <span className="font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
                {searchResults.length} ranked
              </span>
            </div>

            {searchQuery.isPending ? (
              <div className="mt-2">
                <SearchSkeleton />
              </div>
            ) : searchQuery.isError ? (
              <div className="mt-2">
                <QueryError
                  title="Hybrid search failed"
                  error={searchQuery.error}
                  onRetry={() => {
                    void searchQuery.refetch();
                  }}
                />
              </div>
            ) : searchResults.length === 0 ? (
              <p className="mt-2 rounded-lg border border-dashed border-line/70 bg-ink-950/30 px-3 py-4 text-xs leading-relaxed text-mist-400">
                No SOP matched this query. Remove the error-code filter or try a
                broader symptom description.
              </p>
            ) : (
              <div className="mt-2 grid gap-2 md:grid-cols-2">
                {searchResults.map((result) => (
                  <SearchResultCard
                    key={result.runbook_code}
                    result={result}
                    selected={selected?.runbook_code === result.runbook_code}
                    onSelect={setSelectedCode}
                  />
                ))}
              </div>
            )}
          </div>
        )}
      </section>

      {libraryQuery.isPending ? (
        <section
          aria-busy="true"
          aria-labelledby="library-loading-heading"
          className="panel overflow-hidden"
        >
          <div className="border-b border-line/60 px-4 py-4 sm:px-5">
            <p className="eyebrow">Knowledge base</p>
            <h2
              id="library-loading-heading"
              className="mt-1 text-lg font-medium text-mist-50"
            >
              Loading SOP library
            </h2>
          </div>
          <LibrarySkeleton />
        </section>
      ) : libraryQuery.isError ? (
        <QueryError
          title="SOP library unavailable"
          error={libraryQuery.error}
          onRetry={handleRefreshLibrary}
        />
      ) : (
        <div className="grid gap-4 xl:grid-cols-[22rem_minmax(0,1fr)]">
          <section
            aria-labelledby="library-heading"
            className="panel overflow-hidden"
          >
            <div className="border-b border-line/60 px-4 py-4">
              <p className="eyebrow">Library</p>
              <h2
                id="library-heading"
                className="mt-1 text-lg font-medium text-mist-50"
              >
                SOP catalog
              </h2>
              <p className="mt-1 font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500">
                {runbooks.length} runbooks seeded
              </p>
            </div>
            {runbooks.length === 0 ? (
              <div className="flex flex-col items-center gap-2 px-4 py-10 text-center">
                <BookOpenText
                  aria-hidden="true"
                  className="size-6 text-mist-500"
                />
                <p className="text-sm font-medium text-mist-200">
                  No runbooks indexed
                </p>
                <p className="max-w-xs text-xs leading-relaxed text-mist-500">
                  Run the backend seed and runbook indexer to populate the SOP
                  knowledge base.
                </p>
              </div>
            ) : (
              <div className="space-y-2 p-3">
                {runbooks.map((runbook) => (
                  <RunbookListItem
                    key={runbook.runbook_code}
                    runbook={runbook}
                    selected={selected?.runbook_code === runbook.runbook_code}
                    onSelect={setSelectedCode}
                  />
                ))}
              </div>
            )}
          </section>

          <RunbookViewer runbook={selected} />
        </div>
      )}
    </div>
  );
}
