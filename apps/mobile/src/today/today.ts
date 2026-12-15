/**
 * What the Today screen shows (Phase 12 D2): what needs the owner now, read
 * from existing endpoints only. Nothing here marks anything seen: approvals
 * are counted with `GET /badges` (listing them would stop their reminders).
 */
import type { ApiClient, CalendarEvent, Commitment, SecurityReport } from '@/api/client';

export interface TodayData {
  /** Each part is null when it couldn't be loaded; the rest still show. */
  approvals: number | null;
  /** Open commitments due today or earlier, soonest first. */
  due: Commitment[] | null;
  /** Today's events that aren't cancelled, by start. */
  events: CalendarEvent[] | null;
  /** Suggestions waiting, and the tasks they came from. */
  suggested: { count: number; tasks: string[] } | null;
  guardian: Pick<SecurityReport, 'open_findings' | 'kill_switch' | 'audit_log_ok'> | null;
}

/** A local date as YYYY-MM-DD (commitment due dates are dates, not times). */
export function localDay(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

const settled = <T>(r: PromiseSettledResult<T>): T | null => (r.status === 'fulfilled' ? r.value : null);

export async function loadToday(api: ApiClient, now: Date = new Date()): Promise<TodayData> {
  const start = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const end = new Date(start.getTime() + 24 * 60 * 60 * 1000);
  const today = localDay(now);
  // Each part on its own: one that fails (or throws at once) leaves the rest.
  const part = <T>(f: () => Promise<T>) => Promise.resolve().then(f);
  const [badges, open, events, suggested, report] = await Promise.allSettled([
    part(() => api.badges()),
    part(() => api.commitments({ status: 'open' })),
    part(() => api.calendarEvents(start, end)),
    part(() => api.commitments({ status: 'suggested' })),
    part(() => api.securityReport()),
  ]);
  const b = settled(badges);
  const o = settled(open);
  const e = settled(events);
  const s = settled(suggested);
  const r = settled(report);
  return {
    approvals: b ? Math.max(0, b.approvals_waiting) : null,
    due: o
      ? o.items.filter((c) => c.due !== null && c.due <= today).sort((x, y) => x.due!.localeCompare(y.due!))
      : null,
    events: e
      ? e
          .filter((ev) => ev.status !== 'cancelled' && new Date(ev.ends_at) > start)
          .sort((x, y) => x.starts_at.localeCompare(y.starts_at))
      : null,
    suggested: s
      ? {
          count: s.items.length,
          tasks: [...new Set(s.items.map((c) => c.task_id).filter((id): id is string => id !== null))],
        }
      : null,
    guardian: r
      ? { open_findings: r.open_findings, kill_switch: r.kill_switch, audit_log_ok: r.audit_log_ok }
      : null,
  };
}

export type GuardianLevel = 'calm' | 'notice' | 'alert';

/** The Guardian's state in words (a glow always comes with a word). */
export function guardianState(g: NonNullable<TodayData['guardian']>): { level: GuardianLevel; text: string } {
  if (!g.audit_log_ok) return { level: 'alert', text: 'The activity log failed its check' };
  if (g.kill_switch) return { level: 'alert', text: 'Paused: the kill switch is on' };
  if (g.open_findings > 0) {
    return {
      level: 'notice',
      text: `${g.open_findings} finding${g.open_findings === 1 ? '' : 's'} to review`,
    };
  }
  return { level: 'calm', text: 'All clear' };
}

/** How many things need the owner: the hero card's number. */
export function needsYou(d: TodayData): number {
  const findings =
    d.guardian && guardianState(d.guardian).level !== 'calm' ? Math.max(1, d.guardian.open_findings) : 0;
  return (d.approvals ?? 0) + (d.due?.length ?? 0) + (d.suggested?.count ?? 0) + findings;
}
