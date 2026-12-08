/** What the Google connection allows, in words (#375): the labels follow the
 * grant instead of always saying "read-only". */
import type { GoogleStatus } from '@/api/client';

type Grants = Pick<GoogleStatus, 'drafts_enabled' | 'calendar_enabled'>;

/** "read-only", "read, plus drafts", "read, plus its own calendar", or both. */
export function accessLabel(g: Grants): string {
  const extra = [g.drafts_enabled ? 'drafts' : null, g.calendar_enabled ? 'its own calendar' : null].filter(
    Boolean,
  );
  return extra.length === 0 ? 'read-only' : `read, plus ${extra.join(' and ')}`;
}

/** The same, starting with a capital: for the start of a sentence. */
export function accessSentence(g: Grants): string {
  const label = accessLabel(g);
  return label.charAt(0).toUpperCase() + label.slice(1);
}
