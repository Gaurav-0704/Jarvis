/**
 * What the Google connection was granted, in words (#375). The core derives
 * `drafts_enabled` and `calendar_enabled` from the scopes Google actually
 * granted, so labels built here follow the grant, not what was asked for.
 */
import type { GoogleStatus } from '@/api/client';

type Granted = Pick<GoogleStatus, 'drafts_enabled' | 'calendar_enabled'>;

/** A short tag for after the account name, e.g. "read-only" or "read, drafts". */
export function accessTag(s: Granted): string {
  const extra = [s.drafts_enabled && 'drafts', s.calendar_enabled && 'calendar'].filter(Boolean);
  return extra.length === 0 ? 'read-only' : ['read', ...extra].join(', ');
}

/** A sentence for the connection card. It never claims more than was granted. */
export function accessSentence(s: Granted): string {
  const acts = [
    s.drafts_enabled && 'creates drafts (never sends)',
    s.calendar_enabled && 'adds events to its own calendar',
  ].filter((part): part is string => Boolean(part));
  if (acts.length === 0) return 'Read-only.';
  return `Reads mail; ${acts.join(' and ')}, each with your approval.`;
}

/** Whether the connection works now: connected and not waiting for a reconnect. */
export function isActive(s: Pick<GoogleStatus, 'connected' | 'status'>): boolean {
  return s.connected && s.status === 'active';
}

/** Where the assistant's calendar stands, as the Settings card would show it. */
export type CalendarAccess = 'granted' | 'off' | 'not_connected' | 'needs_reconnect';

export function calendarAccess(
  s: Pick<GoogleStatus, 'connected' | 'status' | 'calendar_enabled'>,
): CalendarAccess {
  if (!s.connected) return 'not_connected';
  if (s.status !== 'active') return 'needs_reconnect';
  return s.calendar_enabled ? 'granted' : 'off';
}
