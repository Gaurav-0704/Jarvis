import type { CalendarEvent } from '@/api/client';
import { dayKey, formatDay } from '@/format';

export const AGENDA_DAYS = 14;

/** Group events (already sorted by start) into one section per local day. */
export function groupByDay(events: CalendarEvent[]) {
  const sections: { key: string; title: string; data: CalendarEvent[] }[] = [];
  for (const e of events) {
    const key = dayKey(e.starts_at);
    const last = sections[sections.length - 1];
    if (last?.key === key) last.data.push(e);
    else sections.push({ key, title: formatDay(e.starts_at), data: [e] });
  }
  return sections;
}
