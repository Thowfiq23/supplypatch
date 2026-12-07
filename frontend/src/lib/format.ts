/** Shared display formatters for the operations control tower. */

const UTC_CLOCK = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

const UTC_TIME = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const UTC_DATE_TIME = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  day: "2-digit",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const QUANTITY = new Intl.NumberFormat("en-IN");

export function formatUtcClock(epochMs: number): string {
  return epochMs > 0 ? UTC_CLOCK.format(new Date(epochMs)) : "--:--:--";
}

export function formatUtcTime(value: string): string {
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? value : UTC_TIME.format(new Date(parsed));
}

export function formatUtcDateTime(value: string): string {
  const parsed = Date.parse(value);
  return Number.isNaN(parsed)
    ? value
    : `${UTC_DATE_TIME.format(new Date(parsed))} UTC`;
}

export function formatQuantity(value: number): string {
  return QUANTITY.format(value);
}

/** Format a non-negative second count as ``MM:SS``, ``HH:MM:SS``, or ``Xd HHh``. */
export function formatDuration(totalSeconds: number): string {
  const safeSeconds = Math.max(0, Math.floor(totalSeconds));
  const days = Math.floor(safeSeconds / 86_400);
  const hours = Math.floor((safeSeconds % 86_400) / 3_600);
  const minutes = Math.floor((safeSeconds % 3_600) / 60);
  const seconds = safeSeconds % 60;

  if (days > 0) {
    return `${days}d ${String(hours).padStart(2, "0")}h`;
  }
  if (hours > 0) {
    return `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
  }
  return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}
