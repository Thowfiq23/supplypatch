import {
  ArchiveX,
  BookOpenText,
  ChevronRight,
  FlaskConical,
  LayoutDashboard,
  LockKeyhole,
  RadioTower,
  ScrollText,
  ShieldCheck,
  TimerReset,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { NavLink, Outlet, useLocation, useMatch } from "react-router-dom";

import { cn } from "@/lib/cn";

interface NavItem {
  readonly to: string;
  readonly label: string;
  readonly hint: string;
  readonly icon: LucideIcon;
  readonly end?: boolean;
}

interface RouteContext {
  readonly label: string;
  readonly code: string;
}

const CONTROL_TOWER_NAV: NavItem = {
  to: "/",
  label: "Control Tower",
  hint: "Incident queue",
  icon: LayoutDashboard,
  end: true,
};

const CHAOS_LAB_NAV: NavItem = {
  to: "/chaos",
  label: "Chaos Lab",
  hint: "Fault injection",
  icon: FlaskConical,
};

const DLQ_NAV: NavItem = {
  to: "/dlq",
  label: "DLQ Inspector",
  hint: "Partner payloads",
  icon: ArchiveX,
};

const REFERENCE_NAVIGATION: readonly NavItem[] = [
  {
    to: "/runbooks",
    label: "Runbooks",
    hint: "Hybrid SOP search",
    icon: BookOpenText,
  },
  {
    to: "/audit",
    label: "Patch Audit",
    hint: "Immutable history",
    icon: ScrollText,
  },
];

const ROUTE_CONTEXT: Readonly<Record<string, RouteContext>> = {
  "/": { label: "Control Tower", code: "OPS-01" },
  "/chaos": { label: "Chaos Lab", code: "LAB-05" },
  "/dlq": { label: "DLQ Inspector", code: "DLQ-03" },
  "/runbooks": { label: "Runbooks", code: "SOP-02" },
  "/audit": { label: "Patch Audit", code: "AUD-04" },
};

const UNKNOWN_ROUTE: RouteContext = {
  label: "Not Found",
  code: "ERR-404",
};

const UTC_TIME = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const UTC_DATE = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  day: "2-digit",
  month: "short",
  year: "numeric",
});

function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

function resolveRouteContext(pathname: string): RouteContext {
  const normalizedPath =
    pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;
  const incidentMatch = /^\/incidents\/([^/]+)$/.exec(normalizedPath);
  const incidentId = incidentMatch?.[1];
  if (incidentId !== undefined) {
    return {
      label: "Triage Console",
      code: safeDecode(incidentId).toUpperCase(),
    };
  }

  return ROUTE_CONTEXT[normalizedPath] ?? UNKNOWN_ROUTE;
}

function BrandMark(): ReactElement {
  return (
    <span
      aria-hidden="true"
      className="relative grid size-10 shrink-0 place-items-center rounded-lg border border-signal/30 bg-signal/[0.07]"
    >
      <svg
        viewBox="0 0 32 32"
        fill="none"
        className="size-6 text-signal"
        aria-hidden="true"
      >
        <path
          d="M7 10.5 16 5l9 5.5v11L16 27l-9-5.5v-11Z"
          stroke="currentColor"
          strokeWidth="1.6"
          strokeLinejoin="round"
        />
        <path
          d="M11.5 15.5h9M11.5 19.5h5.5"
          stroke="currentColor"
          strokeWidth="1.6"
          strokeLinecap="round"
        />
        <circle cx="23" cy="23" r="2.4" fill="currentColor" />
      </svg>
      <span className="absolute inset-0 rounded-lg ring-1 ring-inset ring-white/[0.04]" />
    </span>
  );
}

function NavRow({
  item,
  onNavigate,
}: {
  readonly item: NavItem;
  readonly onNavigate?: () => void;
}): ReactElement {
  const Icon = item.icon;

  return (
    <NavLink
      to={item.to}
      end={item.end}
      onClick={onNavigate}
      className={({ isActive }) =>
        cn(
          "group relative flex min-w-[8.75rem] items-center gap-3 rounded-lg border px-3 py-2.5 transition-colors duration-150 lg:min-w-0",
          isActive
            ? "border-signal/30 bg-signal/[0.08] text-mist-50"
            : "border-transparent text-mist-400 hover:border-line/80 hover:bg-ink-850/80 hover:text-mist-100",
        )
      }
    >
      {({ isActive }) => (
        <>
          <span
            aria-hidden="true"
            className={cn(
              "absolute left-0 top-1/2 h-6 w-px -translate-y-1/2 rounded-full transition-opacity",
              isActive ? "bg-signal opacity-100" : "bg-transparent opacity-0",
            )}
          />
          <Icon
            aria-hidden="true"
            className={cn(
              "size-[18px] shrink-0 transition-colors",
              isActive
                ? "text-signal"
                : "text-mist-500 group-hover:text-mist-400",
            )}
          />
          <span className="min-w-0">
            <span className="block truncate text-sm font-medium">
              {item.label}
            </span>
            <span className="hidden truncate font-mono text-[10px] uppercase tracking-[0.14em] text-mist-500 lg:block">
              {item.hint}
            </span>
          </span>
          {isActive ? (
            <span className="ml-auto hidden font-mono text-[9px] uppercase tracking-[0.18em] text-signal lg:block">
              Live
            </span>
          ) : null}
        </>
      )}
    </NavLink>
  );
}

function TriageNavRow({
  incidentId,
}: {
  readonly incidentId: string | undefined;
}): ReactElement {
  if (incidentId === undefined) {
    return (
      <div className="flex min-w-[8.75rem] items-center gap-3 rounded-lg border border-dashed border-line/80 px-3 py-2.5 text-mist-500 lg:min-w-0">
        <RadioTower aria-hidden="true" className="size-[18px] shrink-0" />
        <span className="min-w-0">
          <span className="block truncate text-sm font-medium">
            Triage Console
          </span>
          <span className="block truncate font-mono text-[10px] uppercase tracking-[0.14em]">
            Select an incident
          </span>
        </span>
      </div>
    );
  }

  return (
    <NavLink
      to={`/incidents/${encodeURIComponent(incidentId)}`}
      className={cn(
        "group relative flex min-w-[8.75rem] items-center gap-3 rounded-lg border border-signal/30 bg-signal/[0.08] px-3 py-2.5 text-mist-50 lg:min-w-0",
      )}
    >
      <span
        aria-hidden="true"
        className="absolute left-0 top-1/2 h-6 w-px -translate-y-1/2 rounded-full bg-signal"
      />
      <RadioTower aria-hidden="true" className="size-[18px] shrink-0 text-signal" />
      <span className="min-w-0">
        <span className="block truncate text-sm font-medium">Triage Console</span>
        <span className="block truncate font-mono text-[10px] uppercase tracking-[0.14em] text-signal/80">
          {incidentId}
        </span>
      </span>
      <span className="ml-auto hidden font-mono text-[9px] uppercase tracking-[0.18em] text-signal lg:block">
        Live
      </span>
    </NavLink>
  );
}

function UtcClock(): ReactElement {
  const [now, setNow] = useState<Date>(() => new Date());

  useEffect(() => {
    const timer = window.setInterval(() => {
      setNow(new Date());
    }, 1000);

    return () => {
      window.clearInterval(timer);
    };
  }, []);

  return (
    <div className="flex items-center gap-2 font-mono text-[10px] uppercase tracking-[0.12em] text-mist-500">
      <time dateTime={now.toISOString()} className="tabular-nums text-mist-200">
        {UTC_TIME.format(now)}
      </time>
      <span aria-hidden="true" className="hidden text-line sm:inline">
        /
      </span>
      <span className="hidden sm:inline">UTC</span>
      <span aria-hidden="true" className="hidden text-line sm:inline">
        /
      </span>
      <span className="hidden md:inline">{UTC_DATE.format(now)}</span>
    </div>
  );
}

/**
 * Persistent NOC shell: product navigation, route context, and the UTC
 * operating clock. Page modules render into the single ``Outlet``.
 */
export function Layout(): ReactElement {
  const location = useLocation();
  const triageMatch = useMatch("/incidents/:id");
  const route = resolveRouteContext(location.pathname);
  const activeIncidentId = triageMatch?.params.id;

  return (
    <div className="min-h-dvh lg:grid lg:grid-cols-[17.5rem_minmax(0,1fr)]">
      <a href="#main-content" className="skip-link">
        Skip to content
      </a>

      <aside className="relative z-20 border-b border-line/70 bg-ink-900/90 lg:sticky lg:top-0 lg:flex lg:h-dvh lg:flex-col lg:border-b-0 lg:border-r">
        <div className="min-w-0 px-4 py-4 sm:px-5 lg:flex-1 lg:overflow-y-auto lg:py-6">
          <div className="flex items-center gap-3">
            <BrandMark />
            <div className="min-w-0">
              <p className="font-mono text-sm font-semibold uppercase tracking-[0.22em] text-mist-50">
                SupplyPatch
              </p>
              <p className="mt-0.5 font-mono text-[9px] uppercase tracking-[0.24em] text-mist-500">
                Operations Control Tower
              </p>
            </div>
            <span className="ml-auto hidden items-center gap-2 rounded-full border border-mint/20 bg-mint/[0.06] px-2.5 py-1 font-mono text-[9px] uppercase tracking-[0.16em] text-mint lg:flex">
              <span
                aria-hidden="true"
                className="size-1.5 animate-pulse-soft rounded-full bg-mint"
              />
              Local
            </span>
          </div>

          <nav
            aria-label="Primary"
            className="-mx-1 mt-5 flex gap-2 overflow-x-auto px-1 pb-1 lg:mx-0 lg:mt-9 lg:flex-col lg:gap-1 lg:overflow-visible lg:px-0 lg:pb-0"
          >
            <p className="hidden pb-1 pl-3 font-mono text-[9px] uppercase tracking-[0.24em] text-mist-500 lg:block">
              Response
            </p>
            <NavRow item={CONTROL_TOWER_NAV} />
            <TriageNavRow incidentId={activeIncidentId} />
            <NavRow item={CHAOS_LAB_NAV} />
            <NavRow item={DLQ_NAV} />

            <p className="hidden pb-1 pl-3 pt-5 font-mono text-[9px] uppercase tracking-[0.24em] text-mist-500 lg:block">
              Reference
            </p>
            {REFERENCE_NAVIGATION.map((item) => (
              <NavRow key={item.to} item={item} />
            ))}
          </nav>
        </div>

        <div className="hidden shrink-0 p-4 lg:block">
          <div className="rounded-xl border border-line/70 bg-ink-950/60 p-4">
            <div className="flex items-center gap-2">
              <ShieldCheck aria-hidden="true" className="size-4 text-mint" />
              <p className="font-mono text-[10px] font-medium uppercase tracking-[0.18em] text-mist-200">
                Safety envelope
              </p>
            </div>
            <ul className="mt-3 space-y-2.5 text-xs leading-relaxed text-mist-400">
              <li className="flex gap-2.5">
                <LockKeyhole
                  aria-hidden="true"
                  className="mt-0.5 size-3.5 shrink-0 text-mist-500"
                />
                Dry-run preview required before commit
              </li>
              <li className="flex gap-2.5">
                <TimerReset
                  aria-hidden="true"
                  className="mt-0.5 size-3.5 shrink-0 text-mist-500"
                />
                HMAC approval token expires in 10 minutes
              </li>
            </ul>
            <div className="mt-4 flex items-center justify-between border-t border-line/60 pt-3 font-mono text-[9px] uppercase tracking-[0.16em] text-mist-500">
              <span>v0.1.0</span>
              <span className="text-mint/80">Sandbox profile</span>
            </div>
          </div>
        </div>
      </aside>

      <div className="relative flex min-w-0 flex-col">
        <header className="sticky top-0 z-10 border-b border-line/60 bg-ink-950/80 backdrop-blur-xl">
          <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 px-4 py-3 sm:px-6 lg:px-8">
            <div className="flex min-w-0 items-center gap-2">
              <span className="hidden font-mono text-[9px] uppercase tracking-[0.2em] text-mist-500 sm:inline">
                SupplyPatch
              </span>
              <ChevronRight
                aria-hidden="true"
                className="hidden size-3.5 text-line sm:block"
              />
              <span className="truncate font-mono text-[11px] uppercase tracking-[0.18em] text-mist-200">
                {route.label}
              </span>
              <span className="hidden rounded border border-line/80 bg-ink-900 px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-[0.12em] text-mist-500 md:inline">
                {route.code}
              </span>
            </div>
            <UtcClock />
          </div>
        </header>

        <main
          id="main-content"
          className="relative min-w-0 flex-1 px-4 pb-16 pt-6 sm:px-6 lg:px-8 lg:pt-8"
        >
          <div
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 -z-10 bg-grid opacity-[0.16] [mask-image:linear-gradient(to_bottom,black,transparent_70%)]"
          />
          <div className="mx-auto w-full max-w-[1440px] animate-rise-in">
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  );
}
