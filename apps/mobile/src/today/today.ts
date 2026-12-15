/**
 * What the Today screen shows (Phase 12 D2): what needs the owner now, read
 * from existing endpoints only. Nothing here marks anything seen: approvals
 * are counted with `GET /badges` (listing them would stop their reminders).
 */
import type { ApiClient, CalendarEvent, Commitment, SecurityReport } from '@/api/client';

/** A count from one page: `more` when the list has another page ("50+"). */
export interface Counted {
  count: number;
  more: boolean;
}

export interface Guardian extends Pick<SecurityReport, 'open_findings' | 'kill_switch' | 'audit_log_ok'> {
  /** Stop all outbound is on (Settings): nothing is sent. Null if unknown. */
  outbound_stopped: boolean | null;
}

export interface TodayData {
  /** Each part is null when it couldn't be loaded; the rest still show. */
  approvals: number | null;
  /** Open commitments due today or earlier, soonest first. */
  due: (Counted & { items: Commitment[] }) | null;
  /** Today's events that aren't cancelled, by start. */
  events: CalendarEvent[] | null;
  /** Suggestions waiting, and the tasks they came from. */
  suggested: (Counted & { tasks: string[] }) | null;
  guardian: Guardian | null;
}

/** A local date as YYYY-MM-DD (commitment due dates are dates, not times). */
export function localDay(d: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** "3", or "50+" when there is more than one page. */
export function countText(c: Counted): string {
  return `${c.count}${c.more ? '+' : ''}`;
}

const settled = <T>(r: PromiseSettledResult<T>): T | null => (r.status === 'fulfilled' ? r.value : null);

export async function loadToday(api: ApiClient, now: Date = new Date()): Promise<TodayData> {
  const start = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const end = new Date(start.getTime() + 24 * 60 * 60 * 1000);
  const today = localDay(now);
  // Each part on its own: one that fails (or throws at once) leaves the rest.
  const part = <T>(f: () => Promise<T>) => Promise.resolve().then(f);
  const [badges, open, events, suggested, report, outbound] = await Promise.allSettled([
    part(() => api.badges()),
    // The server keeps only what is due by today (#633 review), so a page of
    // 50 is 50 due, not 50 of any date.
    part(() => api.commitments({ status: 'open', due_by: today })),
    part(() => api.calendarEvents(start, end)),
    part(() => api.commitments({ status: 'suggested' })),
    part(() => api.securityReport()),
    part(() => api.outbound()),
  ]);
  const b = settled(badges);
  const o = settled(open);
  const e = settled(events);
  const s = settled(suggested);
  const r = settled(report);
  const out = settled(outbound);
  const due = o
    ? o.items.filter((c) => c.due !== null && c.due <= today).sort((x, y) => x.due!.localeCompare(y.due!))
    : null;
  return {
    approvals: b ? Math.max(0, b.approvals_waiting) : null,
    due: o && due ? { items: due, count: due.length, more: o.next_cursor !== null } : null,
    events: e
      ? e
          .filter((ev) => ev.status !== 'cancelled' && new Date(ev.ends_at) > start)
          .sort((x, y) => x.starts_at.localeCompare(y.starts_at))
      : null,
    suggested: s
      ? {
          count: s.items.length,
          more: s.next_cursor !== null,
          tasks: [...new Set(s.items.map((c) => c.task_id).filter((id): id is string => id !== null))],
        }
      : null,
    guardian: r
      ? {
          open_findings: r.open_findings,
          kill_switch: r.kill_switch,
          audit_log_ok: r.audit_log_ok,
          outbound_stopped: out ? out.stopped : null,
        }
      : null,
  };
}

export type GuardianLevel = 'calm' | 'notice' | 'alert';

/** The Guardian's state in words (a glow always comes with a word). Every
 * condition that holds is said, the most serious first. */
export function guardianState(g: Guardian): { level: GuardianLevel; text: string } {
  const alerts = [
    !g.audit_log_ok && 'The activity log failed its check',
    g.kill_switch && 'Paused: the kill switch is on',
  ].filter((x): x is string => Boolean(x));
  const notices = [
    g.outbound_stopped && 'Outbound is stopped: nothing is sent',
    g.open_findings > 0 && `${g.open_findings} finding${g.open_findings === 1 ? '' : 's'} to review`,
  ].filter((x): x is string => Boolean(x));
  const all = [...alerts, ...notices];
  if (all.length === 0) return { level: 'calm', text: 'All clear' };
  return { level: alerts.length ? 'alert' : 'notice', text: all.join('. ') };
}

/** How many things need the owner: the hero card's number. */
export function needsYou(d: TodayData): Counted {
  const g = d.guardian ? guardianState(d.guardian) : null;
  const findings = g && g.level !== 'calm' ? Math.max(1, d.guardian!.open_findings) : 0;
  return {
    count: (d.approvals ?? 0) + (d.due?.count ?? 0) + (d.suggested?.count ?? 0) + findings,
    more: Boolean(d.due?.more || d.suggested?.more),
  };
}
