/** Display formatting for timestamps from the core (ISO 8601, UTC). */

const dateTime = new Intl.DateTimeFormat(undefined, {
  dateStyle: 'medium',
  timeStyle: 'short',
});
const time = new Intl.DateTimeFormat(undefined, { timeStyle: 'short' });
const day = new Intl.DateTimeFormat(undefined, { weekday: 'long', month: 'short', day: 'numeric' });

export function formatDateTime(iso: string): string {
  return dateTime.format(new Date(iso));
}

/**
 * A start and end in a named zone, e.g. "Dec 15, 2026, 3:00 PM to 3:45 PM"
 * (the end shows only its time on the same day). An unknown zone falls back
 * to the device's; a value that isn't a date is shown as it is (#377).
 */
export function formatRangeIn(startIso: string, endIso: string, zone: string): string {
  const start = new Date(startIso);
  const end = new Date(endIso);
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return `${startIso} to ${endIso}`;
  let timeZone: string | undefined = zone || undefined;
  try {
    new Intl.DateTimeFormat(undefined, { timeZone });
  } catch {
    timeZone = undefined;
  }
  const full = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short', timeZone });
  const dayOf = new Intl.DateTimeFormat('en-CA', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' });
  const sameDay = dayOf.format(start) === dayOf.format(end);
  const tail = sameDay
    ? new Intl.DateTimeFormat(undefined, { timeStyle: 'short', timeZone }).format(end)
    : full.format(end);
  return `${full.format(start)} to ${tail}`;
}

export function formatTime(iso: string): string {
  return time.format(new Date(iso));
}

export function formatDay(iso: string): string {
  return day.format(new Date(iso));
}

/** Local calendar-day key (YYYY-MM-DD) for grouping events by day. */
export function dayKey(iso: string): string {
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** Human label for an audit action like `task.create` -> "Task create". */
export function actionLabel(action: string): string {
  const words = action.replace(/[._]/g, ' ').trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}
