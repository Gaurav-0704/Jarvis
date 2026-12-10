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
