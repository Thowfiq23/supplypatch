import { ArrowUpRight, Boxes, ShieldCheck, Waypoints } from "lucide-react";
import type { ReactElement } from "react";

interface ScaffoldPageProps {
  readonly code: string;
  readonly title: string;
  readonly description: string;
  readonly routePath: string;
  readonly task: string;
  readonly surfaces: readonly string[];
  readonly notFound?: boolean;
}

/**
 * Temporary route surface for modules delivered in T5.2-T5.4. It keeps the
 * NOC shell navigable without pretending that unimplemented data is live.
 */
export function ScaffoldPage({
  code,
  title,
  description,
  routePath,
  task,
  surfaces,
  notFound = false,
}: ScaffoldPageProps): ReactElement {
  return (
    <section className="space-y-6">
      <header className="flex flex-col gap-5 border-b border-line/70 pb-6 lg:flex-row lg:items-end lg:justify-between">
        <div className="max-w-3xl">
          <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] uppercase tracking-[0.18em] text-mist-500">
            <span
              aria-hidden="true"
              className="size-1.5 rounded-full bg-signal"
            />
            <span>{code}</span>
            <span aria-hidden="true" className="text-line">
              /
            </span>
            <span>{notFound ? "Unregistered route" : "Module scaffold"}</span>
          </div>
          <h1 className="mt-3 text-balance text-3xl font-medium tracking-[-0.02em] text-mist-50 sm:text-4xl">
            {title}
          </h1>
          <p className="mt-3 max-w-2xl text-sm leading-6 text-mist-400">
            {description}
          </p>
        </div>

        <div className="flex shrink-0 items-center gap-3 self-start rounded-lg border border-line/70 bg-ink-900/70 px-3.5 py-2.5 lg:self-auto">
          <Waypoints aria-hidden="true" className="size-4 text-signal" />
          <div className="font-mono text-[10px] uppercase tracking-[0.14em]">
            <p className="text-mist-500">Route mount</p>
            <p className="mt-0.5 normal-case tracking-normal text-mist-200">
              {routePath}
            </p>
          </div>
        </div>
      </header>

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1.5fr)_minmax(18rem,1fr)]">
        <article className="panel relative overflow-hidden p-6 sm:p-8">
          <span
            aria-hidden="true"
            className="pointer-events-none absolute -right-5 -top-10 select-none font-mono text-[8rem] font-semibold leading-none tracking-tighter text-white/[0.025]"
          >
            {code.slice(0, 3)}
          </span>
          <div className="relative max-w-xl">
            <div className="flex size-11 items-center justify-center rounded-lg border border-line/80 bg-ink-850">
              <Boxes aria-hidden="true" className="size-5 text-signal" />
            </div>
            <p className="eyebrow mt-6">Module slot</p>
            <h2 className="mt-2 text-xl font-medium tracking-tight text-mist-50">
              {notFound
                ? "No control-tower surface is mounted here"
                : "Shell wired. Surface module pending."}
            </h2>
            <p className="mt-3 text-sm leading-6 text-mist-400">
              {notFound
                ? "Use the primary navigation to return to a registered operations module."
                : "The route, layout, API client, and query provider are ready. This surface is intentionally inert until its implementation task lands."}
            </p>

            {surfaces.length > 0 ? (
              <ul className="mt-6 flex flex-wrap gap-2" aria-label="Planned surfaces">
                {surfaces.map((surface) => (
                  <li
                    key={surface}
                    className="rounded-md border border-line/80 bg-ink-950/70 px-2.5 py-1.5 font-mono text-[10px] uppercase tracking-[0.12em] text-mist-400"
                  >
                    {surface}
                  </li>
                ))}
              </ul>
            ) : null}

            <div className="mt-8 flex items-center gap-2 border-t border-line/60 pt-4 font-mono text-[10px] uppercase tracking-[0.16em] text-mist-500">
              <ArrowUpRight aria-hidden="true" className="size-3.5 text-signal" />
              <span>{task}</span>
            </div>
          </div>
        </article>

        <aside className="panel p-5 sm:p-6">
          <div className="flex items-center gap-2">
            <ShieldCheck aria-hidden="true" className="size-4 text-mint" />
            <p className="font-mono text-[10px] font-medium uppercase tracking-[0.18em] text-mist-200">
              Shell guarantees
            </p>
          </div>
          <ul className="mt-5 space-y-4 text-sm leading-5 text-mist-400">
            <li>
              <p className="font-medium text-mist-200">Correlated requests</p>
              <p className="mt-1 text-xs leading-5">
                Every API call carries a stable{" "}
                <code className="rounded bg-ink-950 px-1 py-0.5 font-mono text-[10px] text-signal">
                  X-Correlation-ID
                </code>{" "}
                header.
              </p>
            </li>
            <li>
              <p className="font-medium text-mist-200">Typed error envelope</p>
              <p className="mt-1 text-xs leading-5">
                HTTP failures surface code, details, and correlation ID together
                for precise operator support.
              </p>
            </li>
            <li>
              <p className="font-medium text-mist-200">Coalesced reads</p>
              <p className="mt-1 text-xs leading-5">
                TanStack Query keeps route data fresh for 10 seconds to absorb
                rapid NOC navigation.
              </p>
            </li>
          </ul>
        </aside>
      </div>
    </section>
  );
}
