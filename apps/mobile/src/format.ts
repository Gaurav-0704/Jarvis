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
 * (the end shows only its time on the same day). With a zone this device
 * doesn't know, or a value that isn't a date, the values are shown as they
 * are, ISO with offset (#377, #409 review).
 */
export function formatRangeIn(startIso: string, endIso: string, zone: string): string {
  const start = new Date(startIso);
  const end = new Date(endIso);
  if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime())) return `${startIso} to ${endIso}`;
  // A zone this device can't format in is never swapped for the device's
  // own: the line is labelled with the payload's zone, and the owner
  // approves what it says. Show the times as sent, offset included (#409 review).
  if (!zone) return `${startIso} to ${endIso}`;
  const timeZone = zone;
  try {
    new Intl.DateTimeFormat(undefined, { timeZone });
  } catch {
    return `${startIso} to ${endIso}`;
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
